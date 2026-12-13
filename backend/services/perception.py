"""Unified Environmental Perception & Digital Twin State Engine for SENTRA."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from core.redis_client import redis_store
from database import SessionLocal
from models.event import Event
from models.room import Room

DEFAULT_TWIN_OBJECTS = [
    {"id": 3, "kind": "table", "x": -2.6, "z": -2.4},
    {"id": 4, "kind": "table", "x": 2.6, "z": -1.6},
    {"id": 5, "kind": "chair", "x": -2.6, "z": -1.2},
    {"id": 6, "kind": "chair", "x": 2.6, "z": -0.4},
]


def _extract_val(sensor_snapshot: dict[str, Any], key: str):
    item = sensor_snapshot.get(key)
    if isinstance(item, dict):
        return item.get("value")
    return item


def get_twin_objects() -> list[dict[str, Any]]:
    stored = redis_store.get_json("twin:objects")
    if isinstance(stored, list):
        return stored
    return [dict(o) for o in DEFAULT_TWIN_OBJECTS]


def save_twin_objects(objects: list[dict[str, Any]]) -> list[dict[str, Any]]:
    cleaned = [
        {
            "id": o["id"],
            "kind": str(o.get("kind", "chair"))[:32],
            "x": round(max(-4.6, min(4.6, float(o.get("x", 0.0)))), 2),
            "z": round(max(-3.6, min(3.6, float(o.get("z", 0.0)))), 2),
        }
        for o in objects
    ]
    redis_store.set_json("twin:objects", cleaned, ttl_seconds=86400 * 7)
    return cleaned


def _classify_thermal(temp: float | None, humidity: float | None) -> str:
    if temp is None:
        return "unknown"
    if temp >= 35.0:
        return "hot"
    if temp >= 28.0:
        return "warm"
    if temp <= 16.0:
        return "cold"
    if humidity is not None and humidity > 75.0:
        return "humid"
    return "comfortable"


def _classify_air(gas_raw: float | None, dust_raw: float | None) -> str:
    if gas_raw is None and dust_raw is None:
        return "unknown"
    g = gas_raw or 0
    d = dust_raw or 0
    if g >= 1800 or d >= 1800:
        return "poor"
    if g >= 1000 or d >= 1000:
        return "moderate"
    return "good"


def _classify_noise(sound_raw: float | None) -> str:
    if sound_raw is None:
        return "unknown"
    if sound_raw >= 2500:
        return "loud"
    if sound_raw >= 1200:
        return "moderate"
    return "quiet"


def _emit_alert_event_once(alert_code: str, severity: str, description: str, zone_code: str = "B") -> None:
    """Persist an environmental alert event to PostgreSQL with 60s Redis cooldown."""
    cooldown_key = f"env:alert_cooldown:{alert_code}"
    if redis_store.client.exists(cooldown_key):
        return
    redis_store.client.setex(cooldown_key, 60, "1")

    db = SessionLocal()
    try:
        room = db.query(Room).filter(Room.zone_code == zone_code).first()
        db.add(
            Event(
                event_type="environmental_alert",
                location=f"Zone {zone_code}",
                description=description,
                room_id=room.room_id if room else None,
                severity=severity,
            )
        )
        db.commit()
    except Exception:
        db.rollback()
    finally:
        db.close()


def build_environment_state(
    sensor_snapshot: dict[str, Any] | None = None,
    detections_payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute unified room perception from sensor data, camera detections, and Zone metadata."""
    if sensor_snapshot is None:
        from api.sensors import get_latest_sensor_readings

        sensor_snapshot = get_latest_sensor_readings()

    if detections_payload is None:
        from camera_service import get_latest_detections_snapshot

        detections_payload = get_latest_detections_snapshot()

    detections = detections_payload.get("detections") or []
    people = [d for d in detections if d.get("label") == "person"]
    objects = [d for d in detections if d.get("label") != "person"]

    db = SessionLocal()
    try:
        rooms = db.query(Room).order_by(Room.zone_code.asc()).all()
        zone_defs = [
            {"zone_code": r.zone_code, "name": r.name, "capacity": r.capacity}
            for r in rooms
        ]
    finally:
        db.close()

    occupancy_by_zone: dict[str, int] = {z["zone_code"]: 0 for z in zone_defs}
    for p in people:
        zc = p.get("zone_code") or "B"
        occupancy_by_zone[zc] = occupancy_by_zone.get(zc, 0) + 1

    temp = _extract_val(sensor_snapshot, "temperature")
    humidity = _extract_val(sensor_snapshot, "humidity")
    light = _extract_val(sensor_snapshot, "light")
    motion = _extract_val(sensor_snapshot, "motion")
    distance = _extract_val(sensor_snapshot, "distance")
    sound_raw = _extract_val(sensor_snapshot, "sound_raw")
    gas_raw = _extract_val(sensor_snapshot, "gas_raw")
    dust_raw = _extract_val(sensor_snapshot, "dust_raw")

    thermal_comfort = _classify_thermal(temp, humidity)
    air_quality = _classify_air(gas_raw, dust_raw)
    noise_level = _classify_noise(sound_raw)
    lighting_state = "bright" if light == 1 else ("dim" if light == 0 else "unknown")

    alerts: list[dict[str, Any]] = []
    if temp is not None and temp >= 35.0:
        msg = f"High temperature threshold exceeded ({temp:.1f}°C)"
        alerts.append({"code": "high_temp", "severity": "warning", "message": msg})
        _emit_alert_event_once("high_temp", "warning", msg, "B")

    if air_quality == "poor":
        msg = f"Poor air quality detected (gas={gas_raw}, dust={dust_raw})"
        alerts.append({"code": "poor_air_quality", "severity": "critical", "message": msg})
        _emit_alert_event_once("poor_air_quality", "critical", msg, "B")

    if noise_level == "loud":
        msg = f"Elevated noise level detected (sound_raw={sound_raw})"
        alerts.append({"code": "high_noise", "severity": "warning", "message": msg})
        _emit_alert_event_once("high_noise", "warning", msg, "C")

    if motion is True and len(people) == 0 and detections_payload.get("updated_at"):
        msg = "PIR motion detected while camera sees 0 people (sensor-vision mismatch)"
        alerts.append({"code": "motion_vision_mismatch", "severity": "warning", "message": msg})

    state = {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "occupancy": {
            "total_people": len(people),
            "by_zone": occupancy_by_zone,
            "zones": [
                {
                    **z,
                    "occupancy": occupancy_by_zone.get(z["zone_code"], 0),
                    "utilization_pct": round(
                        (occupancy_by_zone.get(z["zone_code"], 0) / max(1, z["capacity"])) * 100, 1
                    ),
                }
                for z in zone_defs
            ],
            "people": people,
            "detected_objects": objects,
        },
        "environment": {
            "temperature_c": temp,
            "humidity_pct": humidity,
            "thermal_comfort": thermal_comfort,
            "lighting": lighting_state,
            "light_binary": light,
            "air_quality": air_quality,
            "gas_raw": gas_raw,
            "dust_raw": dust_raw,
            "noise_level": noise_level,
            "sound_raw": sound_raw,
            "motion_active": motion,
            "tof_distance_cm": distance,
            "device_online": bool(sensor_snapshot.get("device_online")),
            "connection_state": sensor_snapshot.get("connection_state", "waiting"),
        },
        "alerts": alerts,
        "twin_objects": get_twin_objects(),
    }
    redis_store.set_json("env:perception:state", state, ttl_seconds=30)
    return state


def evaluate_sensor_perception(sensor_snapshot: dict[str, Any]) -> dict[str, Any]:
    return build_environment_state(sensor_snapshot=sensor_snapshot)


def evaluate_detection_perception(detections_payload: dict[str, Any]) -> dict[str, Any]:
    return build_environment_state(detections_payload=detections_payload)
