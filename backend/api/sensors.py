"""ESP32 sensor ingestion and retrieval with PostgreSQL persistence, Redis caching, and WebSocket push."""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from threading import Lock
from typing import Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.exc import SQLAlchemyError

from api.ws import ws_manager
from core.redis_client import redis_store
from database import SessionLocal
from models.sensor import Sensor, SensorReading

router = APIRouter(prefix="/sensors", tags=["Sensors"])

logger = logging.getLogger(__name__)
_lock = Lock()

STALE_THRESHOLD_SECONDS = 30.0


def empty_reading():
    return {"value": None, "timestamp": None}


SENSOR_FIELDS = (
    "motion",
    "temperature",
    "humidity",
    "light",
    "distance",
    "sound_raw",
    "gas_raw",
    "dust_raw",
)

# Maps incoming ESP32 fields to PostgreSQL sensor types (all 8 sensors persisted).
SENSOR_MAPPING = {
    "motion": ("motion", None),
    "temperature": ("temperature", "C"),
    "humidity": ("humidity", "%"),
    "light": ("light", "binary"),
    "distance": ("distance", "cm"),
    "sound_raw": ("sound", "ADC"),
    "gas_raw": ("gas", "ADC"),
    "dust_raw": ("dust", "ADC"),
}

_latest = {
    "status": "waiting",
    "source": "none",
    "device_id": None,
    "device_online": False,
    "connection_state": "waiting",
    "age_seconds": None,
    **{name: empty_reading() for name in SENSOR_FIELDS},
}


class SensorReadingInput(BaseModel):
    device_id: str = Field(default="ESP32-SENTRA", max_length=64)
    motion: bool
    temperature: float = Field(ge=-40, le=80)
    humidity: float = Field(ge=0, le=100)
    light: int = Field(ge=0, le=1)
    distance: Optional[float] = Field(default=None, ge=0, le=4000)
    sound_raw: Optional[int] = Field(default=None, ge=0, le=4095)
    gas_raw: Optional[int] = Field(default=None, ge=0, le=4095)
    dust_raw: Optional[int] = Field(default=None, ge=0, le=4095)


def _compute_freshness(latest_ts: datetime | None) -> tuple[bool, str, float | None]:
    if latest_ts is None:
        return False, "waiting", None
    ts = latest_ts if latest_ts.tzinfo else latest_ts.replace(tzinfo=timezone.utc)
    age = round(max(0.0, (datetime.now(timezone.utc) - ts).total_seconds()), 2)
    if age <= STALE_THRESHOLD_SECONDS:
        return True, "live", age
    return False, "stale", age


@router.post("/ingest")
def ingest_sensor_readings(reading: SensorReadingInput):
    timestamp = datetime.now(timezone.utc)
    session = SessionLocal()

    try:
        for field_name, (sensor_type, unit) in SENSOR_MAPPING.items():
            value = getattr(reading, field_name)

            # Do not create database records for missing optional values.
            if value is None:
                continue

            sensor = (
                session.query(Sensor)
                .filter(
                    Sensor.sensor_type == sensor_type,
                    Sensor.device_id == reading.device_id,
                    Sensor.is_active.is_(True),
                )
                .first()
            )

            if sensor is None:
                raise ValueError(
                    f"No active PostgreSQL sensor registered for "
                    f"'{sensor_type}' and device '{reading.device_id}'."
                )

            session.add(
                SensorReading(
                    sensor_id=sensor.sensor_id,
                    reading_value=(
                        None if field_name == "motion" else float(value)
                    ),
                    reading_boolean=(
                        value if field_name == "motion" else None
                    ),
                    unit=unit,
                    recorded_at=timestamp,
                )
            )

        # Save all readings together in one transaction.
        session.commit()

    except ValueError as error:
        session.rollback()
        raise HTTPException(status_code=400, detail=str(error))

    except SQLAlchemyError:
        session.rollback()
        logger.exception("Failed to save ESP32 readings to PostgreSQL")
        raise HTTPException(
            status_code=500,
            detail="Could not save sensor readings."
        )

    finally:
        session.close()

    timestamp_text = timestamp.isoformat()

    # Update the in-memory latest values and Redis cache only after database commit.
    snapshot = {
        "status": "success",
        "source": "esp32",
        "device_id": reading.device_id,
        "device_online": True,
        "connection_state": "live",
        "age_seconds": 0.0,
        **{
            name: {
                "value": getattr(reading, name),
                "timestamp": (
                    timestamp_text
                    if getattr(reading, name) is not None
                    else None
                ),
            }
            for name in SENSOR_FIELDS
        },
    }
    with _lock:
        _latest.update(snapshot)

    redis_store.set_json(f"sensors:latest:{reading.device_id}", snapshot, ttl_seconds=15)

    # Evaluate unified environmental perception & threshold alerts, then broadcast.
    from services.perception import evaluate_sensor_perception

    perception_state = evaluate_sensor_perception(snapshot)
    ws_manager.broadcast_sync("sensor_update", snapshot)
    ws_manager.broadcast_sync("environment_update", perception_state)

    return {
        "status": "success",
        "message": "Sensor readings received and saved to PostgreSQL",
        "device_id": reading.device_id,
        "timestamp": timestamp_text,
        "perception": perception_state,
    }


@router.get("/latest")
def get_latest_sensor_readings(device_id: str = "ESP32-SENTRA"):
    cached = redis_store.get_json(f"sensors:latest:{device_id}")
    if cached is not None:
        return {**cached, "cache_hit": True}

    session = SessionLocal()

    try:
        rows = (
            session.query(Sensor.sensor_type, SensorReading)
            .join(
                SensorReading,
                Sensor.sensor_id == SensorReading.sensor_id
            )
            .filter(
                Sensor.device_id == device_id,
                Sensor.is_active.is_(True),
            )
            .order_by(
                SensorReading.recorded_at.desc(),
                SensorReading.reading_id.desc(),
            )
            .limit(40)
            .all()
        )

        result = {
            "status": "waiting",
            "source": "none",
            "device_id": None,
            "device_online": False,
            "connection_state": "waiting",
            "age_seconds": None,
            **{name: empty_reading() for name in SENSOR_FIELDS},
        }

        seen_types = set()
        newest_ts: datetime | None = None

        for sensor_type, reading in rows:
            if sensor_type in seen_types:
                continue

            seen_types.add(sensor_type)
            if newest_ts is None or (
                reading.recorded_at and reading.recorded_at > newest_ts
            ):
                newest_ts = reading.recorded_at

            field_name = next(
                (
                    field
                    for field, (mapped_type, _) in SENSOR_MAPPING.items()
                    if mapped_type == sensor_type
                ),
                None,
            )

            if field_name is None:
                continue

            value = (
                reading.reading_boolean
                if field_name == "motion"
                else reading.reading_value
            )
            ts = (
                reading.recorded_at
                if reading.recorded_at.tzinfo
                else reading.recorded_at.replace(tzinfo=timezone.utc)
            )
            result[field_name] = {
                "value": value,
                "timestamp": ts.isoformat(),
            }

        if seen_types:
            is_live, conn_state, age_s = _compute_freshness(newest_ts)
            result["status"] = "success"
            result["source"] = "postgresql"
            result["device_id"] = device_id
            result["device_online"] = is_live
            result["connection_state"] = conn_state
            result["age_seconds"] = age_s
            redis_store.set_json(f"sensors:latest:{device_id}", result, ttl_seconds=10)

        return result

    except SQLAlchemyError:
        logger.exception("Could not retrieve latest sensor readings")
        raise HTTPException(
            status_code=500,
            detail="Could not retrieve sensor readings from PostgreSQL."
        )

    finally:
        session.close()


@router.get("/history")
def get_sensor_history(
    sensor_type: str | None = Query(default=None, max_length=50),
    device_id: str = Query(default="ESP32-SENTRA", max_length=64),
    limit: int = Query(default=50, ge=1, le=500),
):
    """Return historical time-series sensor readings from PostgreSQL."""
    session = SessionLocal()
    try:
        query = (
            session.query(Sensor.sensor_type, Sensor.sensor_name, SensorReading)
            .join(SensorReading, Sensor.sensor_id == SensorReading.sensor_id)
            .filter(Sensor.device_id == device_id, Sensor.is_active.is_(True))
        )
        if sensor_type:
            query = query.filter(Sensor.sensor_type == sensor_type.strip().lower())

        rows = (
            query.order_by(SensorReading.recorded_at.desc(), SensorReading.reading_id.desc())
            .limit(limit)
            .all()
        )
        return {
            "status": "success",
            "device_id": device_id,
            "count": len(rows),
            "readings": [
                {
                    "reading_id": r.reading_id,
                    "sensor_type": s_type,
                    "sensor_name": s_name,
                    "value": r.reading_boolean if s_type == "motion" else r.reading_value,
                    "unit": r.unit,
                    "recorded_at": (
                        r.recorded_at if r.recorded_at.tzinfo else r.recorded_at.replace(tzinfo=timezone.utc)
                    ).isoformat(),
                }
                for s_type, s_name, r in rows
            ],
        }
    finally:
        session.close()
