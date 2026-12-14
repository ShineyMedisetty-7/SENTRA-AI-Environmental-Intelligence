"""Targeted verification suite for all 20 SENTRA viva evaluation concepts and functional pipelines."""

from __future__ import annotations

import os
import sys
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, text

PROJECT_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = PROJECT_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

# Database configuration is managed in tests/conftest.py for session isolation.
import main as backend_main  # noqa: E402
from core.config import Settings  # noqa: E402
from core.security import create_access_token  # noqa: E402
from database import SessionLocal, ensure_schema_compatibility  # noqa: E402
from models.sensor import Sensor, SensorReading  # noqa: E402
from models.user import User  # noqa: E402
from services.scheduler import start_scheduler, stop_scheduler  # noqa: E402


@pytest.fixture(scope="module")
def client():
    backend_main.init_database()
    with TestClient(backend_main.app) as c:
        yield c
    stop_scheduler()


def _login(client: TestClient, username: str, password: str) -> str:
    res = client.post("/auth/login", json={"username": username, "password": password})
    assert res.status_code == 200
    return res.json()["access_token"]


def test_sql_indexes_fks_normalization_and_legacy_migration(client: TestClient):
    insp = inspect(backend_main.engine)
    event_idxs = {i["name"] for i in insp.get_indexes("events")}
    assert {"ix_events_type_ts", "ix_events_room_ts"}.issubset(event_idxs)

    sr_idxs = {i["name"] for i in insp.get_indexes("sensor_readings")}
    assert "ix_sensor_readings_sensor_recorded" in sr_idxs

    user_idxs = {i["name"] for i in insp.get_indexes("users")}
    assert "ix_users_role_active" in user_idxs

    pay_idxs = {i["name"] for i in insp.get_indexes("payment_transactions")}
    assert {"ix_payments_user_status", "ix_payments_created_at"}.issubset(pay_idxs)

    # Foreign keys on normalized tables
    assert any(fk["referred_table"] == "roles" for fk in insp.get_foreign_keys("users"))
    assert any(fk["referred_table"] == "rooms" for fk in insp.get_foreign_keys("sensors"))
    assert any(fk["referred_table"] == "sensors" for fk in insp.get_foreign_keys("sensor_readings"))
    assert any(fk["referred_table"] == "rooms" for fk in insp.get_foreign_keys("events"))

    # Legacy SQLite table without new columns/indexes receives both columns and indexes safely
    legacy_db = PROJECT_ROOT / "tests" / "legacy_migration_check.db"
    if legacy_db.exists():
        legacy_db.unlink()
    legacy_engine = create_engine(f"sqlite:///{legacy_db.as_posix()}")
    try:
        with legacy_engine.begin() as conn:
            conn.execute(
                text(
                    "CREATE TABLE events (id INTEGER PRIMARY KEY, event_type VARCHAR NOT NULL, "
                    "location VARCHAR, description VARCHAR, person_id INTEGER, timestamp DATETIME)"
                )
            )
            conn.execute(text("INSERT INTO events (id, event_type) VALUES (1, 'legacy_motion')"))

        ensure_schema_compatibility(legacy_engine)
        leg_insp = inspect(legacy_engine)
        cols = {c["name"] for c in leg_insp.get_columns("events")}
        idxs = {i["name"] for i in leg_insp.get_indexes("events")}
        assert {"room_id", "severity", "confidence", "snapshot_path", "legacy_source"}.issubset(cols)
        assert {"ix_events_type_ts", "ix_events_room_ts"}.issubset(idxs)
    finally:
        legacy_engine.dispose()
        if legacy_db.exists():
            legacy_db.unlink(missing_ok=True)


def test_atomic_mid_transaction_rollback_and_redis_cache_refresh(client: TestClient):
    db = SessionLocal()
    try:
        before_count = db.query(SensorReading).count()
        # Temporarily deactivate sound sensor so ingest succeeds for 5 fields then fails on sound_raw
        sound_sensor = (
            db.query(Sensor)
            .filter(Sensor.device_id == "ESP32-SENTRA", Sensor.sensor_type == "sound")
            .first()
        )
        assert sound_sensor is not None
        sound_sensor.is_active = False
        db.commit()

        fail_res = client.post(
            "/sensors/ingest",
            json={
                "device_id": "ESP32-SENTRA",
                "motion": True,
                "temperature": 23.0,
                "humidity": 50.0,
                "light": 1,
                "distance": 80.0,
                "sound_raw": 500,
            },
        )
        assert fail_res.status_code == 400
        # Zero partial SensorReading rows should have been committed
        after_fail_count = db.query(SensorReading).count()
        assert after_fail_count == before_count
    finally:
        sound_sensor = (
            db.query(Sensor)
            .filter(Sensor.device_id == "ESP32-SENTRA", Sensor.sensor_type == "sound")
            .first()
        )
        if sound_sensor is not None:
            sound_sensor.is_active = True
            db.commit()
        db.close()

    # Cache update on fresh ingest
    r1 = client.post(
        "/sensors/ingest",
        json={"device_id": "ESP32-SENTRA", "motion": False, "temperature": 21.5, "humidity": 48.0, "light": 0},
    )
    assert r1.status_code == 200
    assert client.get("/sensors/latest").json()["temperature"]["value"] == 21.5

    r2 = client.post(
        "/sensors/ingest",
        json={"device_id": "ESP32-SENTRA", "motion": True, "temperature": 27.2, "humidity": 55.0, "light": 1, "gas_raw": 450, "dust_raw": 220},
    )
    assert r2.status_code == 200
    latest = client.get("/sensors/latest").json()
    assert latest["temperature"]["value"] == 27.2
    assert latest["gas_raw"]["value"] == 450


def test_jwt_expiry_tamper_and_production_secret_validation(client: TestClient):
    db = SessionLocal()
    try:
        admin_user = db.query(User).filter(User.username == "admin").first()
        assert admin_user is not None
        assert admin_user.role.name == "admin"

        expired_token, _ = create_access_token(admin_user, expires_minutes=-5)
        assert (
            client.get("/auth/me", headers={"Authorization": f"Bearer {expired_token}"}).status_code
            == 401
        )
    finally:
        db.close()

    assert (
        client.get("/auth/me", headers={"Authorization": "Bearer invalid.jwt.token"}).status_code
        == 401
    )

    prod_settings = Settings(app_env="production")
    warnings = prod_settings.validate_production_secrets()
    assert len(warnings) >= 2


def test_rest_status_codes_sanitization_and_payment_idempotency_conflict(client: TestClient):
    admin_token = _login(client, "admin", "Admin@Sentra2026!")
    headers = {"Authorization": f"Bearer {admin_token}"}

    # 422 validation error on invalid payload
    assert client.post("/events/", json={"severity": "invalid"}).status_code == 422

    # Sanitization across Event and Zone text fields
    ev_res = client.post(
        "/events/",
        json={
            "event_type": "security_note",
            "location": "Zone A\x07",
            "description": "<script>alert(1)</script> observed",
        },
    )
    assert ev_res.status_code == 201
    ev_id = ev_res.json()["event"]["id"]
    assert "<script>" not in ev_res.json()["event"]["description"]
    assert "&lt;script&gt;" in ev_res.json()["event"]["description"]
    assert client.get(f"/events/{ev_id}").status_code == 200

    # Zone REST PATCH & DELETE
    z_create = client.post(
        "/zones/",
        json={"zone_code": "Z9", "name": "Temp <b>Lab</b>", "floor": "2", "capacity": 6},
        headers=headers,
    )
    assert z_create.status_code == 201
    assert "&lt;b&gt;" in z_create.json()["zone"]["name"]
    assert client.patch("/zones/Z9", json={"capacity": 8}, headers=headers).status_code == 200
    assert client.delete("/zones/Z9", headers=headers).status_code == 204
    assert client.patch("/zones/Z9", json={"capacity": 9}, headers=headers).status_code == 404

    # Payment idempotency key mismatch -> 409 Conflict
    idem_key = "viva-idem-conflict-001"
    c1 = client.post(
        "/payments/checkout",
        json={"plan_code": "pro", "idempotency_key": idem_key},
        headers=headers,
    )
    assert c1.status_code == 201
    c2 = client.post(
        "/payments/checkout",
        json={"plan_code": "enterprise", "idempotency_key": idem_key},
        headers=headers,
    )
    assert c2.status_code == 409


def test_mongodb_reference_resolution_and_post_delete_404(client: TestClient):
    admin_token = _login(client, "admin", "Admin@Sentra2026!")
    headers = {"Authorization": f"Bearer {admin_token}"}

    ai_res = client.post(
        "/ai/ask",
        json={"question": "Summarize Zone A entrance status", "use_external_llm": False},
    )
    assert ai_res.status_code == 200
    trace_id = ai_res.json()["trace_id"]

    inc = client.post(
        "/mongo/incidents",
        json={
            "title": "Linked trace incident <script>x</script>",
            "severity": "medium",
            "zone_code": "A",
            "trace_id": trace_id,
            "evidence_items": [{"source": "sensor", "summary": "Motion triggered"}],
        },
        headers=headers,
    )
    assert inc.status_code == 201
    inc_id = inc.json()["incident"]["id"]
    assert "&lt;script&gt;" in inc.json()["incident"]["title"]

    resolved = client.get(f"/mongo/incidents/{inc_id}?resolve_refs=true")
    assert resolved.status_code == 200
    assert resolved.json()["incident"]["referenced_trace"]["id"] == trace_id
    assert len(resolved.json()["incident"]["evidence_items"]) == 1

    assert client.delete(f"/mongo/incidents/{inc_id}", headers=headers).status_code == 204
    assert client.get(f"/mongo/incidents/{inc_id}").status_code == 404


def test_cron_scheduler_ssr_perception_intelligence_and_rag(client: TestClient):
    admin_token = _login(client, "admin", "Admin@Sentra2026!")
    headers = {"Authorization": f"Bearer {admin_token}"}

    # Verify CronTrigger registered inside a live FastAPI lifespan event loop
    from dataclasses import replace
    orig_settings = backend_main.settings
    backend_main.settings = replace(orig_settings, enable_scheduler=True)
    try:
        with TestClient(backend_main.app) as sched_client:
            jobs_res = sched_client.get("/jobs/status")
            assert jobs_res.status_code == 200
            assert jobs_res.json()["status"] == "running"
            assert any(
                j["id"] == "daily_midnight_rollup_cron" and "cron" in j["trigger"]
                for j in jobs_res.json()["scheduled"]
            )
    finally:
        backend_main.settings = orig_settings

    # Unified perception + intelligence + RAG
    env_res = client.get("/environment/state")
    assert env_res.status_code == 200
    assert "environment" in env_res.json() and "occupancy" in env_res.json()

    beh = client.get("/intelligence/behavior")
    assert beh.status_code == 200
    anom = client.get("/intelligence/anomalies")
    assert anom.status_code == 200
    pred = client.get("/intelligence/predict")
    assert pred.status_code == 200

    ing = client.post(
        "/ai/rag/ingest",
        json={
            "title": "Server Closet Cooling Policy",
            "content": "Zone D server closet must remain below 30C at all times.",
            "tags": ["cooling", "policy"],
        },
        headers=headers,
    )
    assert ing.status_code == 201

    rag_search = client.get("/ai/rag/search", params={"q": "server closet cooling"})
    assert rag_search.status_code == 200
    assert any("Server Closet Cooling Policy" in c["title"] for c in rag_search.json()["citations"])

    # SSR HTML renders live DB zones and event rows
    ssr_status = client.get("/ssr/status")
    assert ssr_status.status_code == 200
    assert "Entrance" in ssr_status.text
    ssr_report = client.get("/ssr/report")
    assert ssr_report.status_code == 200
    assert "security_note" in ssr_report.text


def test_regressions_camera_yolo_twin_sensors_ws_and_cron_execution(client: TestClient):
    import cv2
    import numpy as np
    from services.mongo_service import mongo_repo
    from services.scheduler import JOB_FUNCTIONS

    # 1. Real YOLOv8n inference via /camera/analyze-frame + /camera/detections + /camera/stop
    blank = np.zeros((240, 320, 3), dtype=np.uint8)
    ok, encoded = cv2.imencode(".jpg", blank)
    assert ok
    frame_res = client.post(
        "/camera/analyze-frame",
        files={"file": ("frame.jpg", encoded.tobytes(), "image/jpeg")},
    )
    assert frame_res.status_code == 200
    assert frame_res.json()["model"] == "YOLOv8n + BoT-SORT"
    assert isinstance(frame_res.json()["detections"], list)

    det_res = client.get("/camera/detections")
    assert det_res.status_code == 200
    assert det_res.json()["model"] == "YOLOv8n + BoT-SORT"
    assert client.post("/camera/stop").status_code == 200

    # 2. Digital Twin object persistence & unified perception state
    twin_put = client.put(
        "/environment/twin-objects",
        json={"objects": [{"id": 99, "kind": "table", "x": 1.2, "z": -0.8}]},
    )
    assert twin_put.status_code == 200
    twin_get = client.get("/environment/twin-objects")
    assert twin_get.status_code == 200
    assert any(o["id"] == 99 and o["kind"] == "table" for o in twin_get.json()["objects"])

    # 3. Sensor history & live WebSocket broadcast on /sensors/ingest
    with client.websocket_connect("/ws/live") as ws:
        welcome = ws.receive_json()
        assert welcome["type"] == "connected"

        ingest = client.post(
            "/sensors/ingest",
            json={
                "device_id": "ESP32-SENTRA",
                "motion": True,
                "temperature": 25.4,
                "humidity": 51.0,
                "light": 1,
                "distance": 95.0,
                "sound_raw": 380,
                "gas_raw": 410,
                "dust_raw": 190,
            },
        )
        assert ingest.status_code == 200

        # Receive broadcast events pushed by ingest_sensor_readings
        seen_types = set()
        for _ in range(2):
            msg = ws.receive_json()
            seen_types.add(msg["type"])
        assert "sensor_update" in seen_types
        assert "environment_update" in seen_types

    hist = client.get("/sensors/history", params={"limit": 10})
    assert hist.status_code == 200
    assert hist.json()["count"] >= 1

    # 4. Cron job function execution persists daily snapshot to MongoDB
    cron_res = JOB_FUNCTIONS["aggregate_daily_metrics"]()
    assert cron_res["job_id"] == "aggregate_daily_metrics"
    assert mongo_repo.daily_metrics.count_documents({}) >= 1
