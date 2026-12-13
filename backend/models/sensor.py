"""Normalized Sensor and SensorReading ORM models with composite indexes."""

from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    func,
)
from sqlalchemy.orm import relationship

from database import Base


class Sensor(Base):
    __tablename__ = "sensors"
    __table_args__ = (
        Index("ix_sensors_device_type_active", "device_id", "sensor_type", "is_active"),
    )

    sensor_id = Column(Integer, primary_key=True, index=True)
    sensor_name = Column(String(100), nullable=False)
    sensor_type = Column(String(50), nullable=False)
    room_id = Column(
        Integer,
        ForeignKey("rooms.room_id"),
        nullable=True,
        index=True,
    )
    device_id = Column(String(100), nullable=True)
    is_active = Column(Boolean, default=True)

    room = relationship("Room", back_populates="sensors")
    readings = relationship("SensorReading", back_populates="sensor")


class SensorReading(Base):
    __tablename__ = "sensor_readings"
    __table_args__ = (
        Index("ix_sensor_readings_sensor_recorded", "sensor_id", "recorded_at"),
    )

    # Integer PK works seamlessly on both SQLite autoincrement and PostgreSQL serial/identity.
    reading_id = Column(
        BigInteger().with_variant(Integer, "sqlite"),
        primary_key=True,
        index=True,
        autoincrement=True,
    )
    sensor_id = Column(
        Integer,
        ForeignKey("sensors.sensor_id"),
        nullable=False,
        index=True,
    )
    reading_value = Column(Float, nullable=True)
    reading_boolean = Column(Boolean, nullable=True)
    unit = Column(String(30), nullable=True)
    recorded_at = Column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
        index=True,
    )

    sensor = relationship("Sensor", back_populates="readings")
