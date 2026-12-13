"""Idempotent database seed helper for roles, default users, rooms, sensors, and plans."""

from __future__ import annotations

from sqlalchemy.orm import Session

from core.security import hash_password
from models.payment import SubscriptionPlan
from models.room import Room
from models.sensor import Sensor
from models.user import Role, User


DEFAULT_ROLES = [
    ("admin", "Full administrative access to SENTRA system, users, zones, and billing"),
    ("operator", "Operational access to cameras, sensors, events, uploads, and AI"),
    ("viewer", "Read-only access to dashboards, events, and reports"),
]

DEFAULT_ROOMS = [
    ("A", "Entrance", "Ground", 8),
    ("B", "Workspace", "Ground", 12),
    ("C", "Meeting Area", "Ground", 10),
]

DEFAULT_SENSORS = [
    ("DHT22 Temperature", "temperature", "ESP32-SENTRA", "B"),
    ("DHT22 Humidity", "humidity", "ESP32-SENTRA", "B"),
    ("LDR Light", "light", "ESP32-SENTRA", "B"),
    ("PIR Motion", "motion", "ESP32-SENTRA", "A"),
    ("VL53L0X Distance", "distance", "ESP32-SENTRA", "A"),
    ("MAX4466 Sound", "sound", "ESP32-SENTRA", "C"),
    ("MQ Gas Sensor", "gas", "ESP32-SENTRA", "B"),
    ("Sharp GP2Y1010AU0F Dust", "dust", "ESP32-SENTRA", "B"),
]

DEFAULT_PLANS = [
    (
        "starter",
        "SENTRA Starter",
        0,
        "USD",
        "month",
        "Single-camera monitoring, 7-day snapshot retention, basic event log",
    ),
    (
        "pro",
        "SENTRA Pro Intelligence",
        2900,
        "USD",
        "month",
        "Multi-step AI agent, 30-day retention, WebSocket alerts, scheduled diagnostics",
    ),
    (
        "enterprise",
        "SENTRA Enterprise",
        9900,
        "USD",
        "month",
        "Multi-zone Digital Twin, priority LLM orchestration, audit & compliance exports",
    ),
]


def seed_initial_data(db: Session) -> None:
    """Ensure baseline roles, default admin/operator/viewer users, rooms, sensors, and plans exist."""
    role_map: dict[str, Role] = {}
    for role_name, desc in DEFAULT_ROLES:
        role = db.query(Role).filter(Role.name == role_name).first()
        if role is None:
            role = Role(name=role_name, description=desc)
            db.add(role)
            db.flush()
        role_map[role_name] = role

    if db.query(User).count() == 0:
        demo_users = [
            ("admin", "admin@sentra.local", "Admin@Sentra2026!", role_map["admin"]),
            ("operator", "operator@sentra.local", "Operator@Sentra2026!", role_map["operator"]),
            ("viewer", "viewer@sentra.local", "Viewer@Sentra2026!", role_map["viewer"]),
        ]
        for username, email, raw_pw, role_obj in demo_users:
            db.add(
                User(
                    username=username,
                    email=email,
                    password_hash=hash_password(raw_pw),
                    role_id=role_obj.role_id,
                    is_active=True,
                )
            )

    room_map: dict[str, Room] = {}
    for zone_code, name, floor, capacity in DEFAULT_ROOMS:
        room = db.query(Room).filter(Room.zone_code == zone_code).first()
        if room is None:
            room = Room(
                zone_code=zone_code, name=name, floor=floor, capacity=capacity
            )
            db.add(room)
            db.flush()
        room_map[zone_code] = room

    for sensor_name, sensor_type, device_id, zone_code in DEFAULT_SENSORS:
        exists = (
            db.query(Sensor)
            .filter(
                Sensor.sensor_type == sensor_type,
                Sensor.device_id == device_id,
            )
            .first()
        )
        if exists is None:
            db.add(
                Sensor(
                    sensor_name=sensor_name,
                    sensor_type=sensor_type,
                    device_id=device_id,
                    room_id=room_map[zone_code].room_id,
                    is_active=True,
                )
            )

    for code, name, price_cents, currency, interval, desc in DEFAULT_PLANS:
        plan = db.query(SubscriptionPlan).filter(SubscriptionPlan.code == code).first()
        if plan is None:
            db.add(
                SubscriptionPlan(
                    code=code,
                    name=name,
                    price_cents=price_cents,
                    currency=currency,
                    billing_interval=interval,
                    description=desc,
                )
            )

    db.commit()
