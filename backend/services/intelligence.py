"""Behavioral intelligence, historical tracking, statistical anomaly detection, and trend prediction."""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy.orm import Session

from models.event import Event
from models.sensor import Sensor, SensorReading
from services.perception import build_environment_state


def analyze_behavior(db: Session, hours: int = 24) -> dict[str, Any]:
    """Derive behavioral patterns, dwell spans, zone transitions, and peak hours from Event history."""
    since = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=hours)
    events = (
        db.query(Event)
        .filter((Event.timestamp >= since) | (Event.timestamp.is_(None)))
        .order_by(Event.timestamp.asc(), Event.id.asc())
        .limit(1000)
        .all()
    )

    person_sessions: dict[int, dict[str, Any]] = {}
    zone_counts: Counter[str] = Counter()
    event_type_counts: Counter[str] = Counter()
    hourly_buckets: dict[str, int] = defaultdict(int)
    transitions: list[str] = []

    for ev in events:
        event_type_counts[ev.event_type] += 1
        loc = ev.location or "Unknown"
        zone_counts[loc] += 1

        if ev.timestamp:
            hourly_buckets[ev.timestamp.strftime("%H:00")] += 1

        if ev.event_type == "zone_transition" and ev.description:
            transitions.append(ev.description)

        if ev.person_id is not None:
            pid = ev.person_id
            sess = person_sessions.setdefault(
                pid,
                {
                    "person_id": pid,
                    "event_count": 0,
                    "zones_visited": [],
                    "first_seen": ev.timestamp,
                    "last_seen": ev.timestamp,
                },
            )
            sess["event_count"] += 1
            if loc not in sess["zones_visited"]:
                sess["zones_visited"].append(loc)
            if ev.timestamp:
                if sess["first_seen"] is None or ev.timestamp < sess["first_seen"]:
                    sess["first_seen"] = ev.timestamp
                if sess["last_seen"] is None or ev.timestamp > sess["last_seen"]:
                    sess["last_seen"] = ev.timestamp

    formatted_people = []
    for pid, sess in sorted(person_sessions.items()):
        dwell_s = 0.0
        if sess["first_seen"] and sess["last_seen"]:
            dwell_s = round(
                max(0.0, (sess["last_seen"] - sess["first_seen"]).total_seconds()), 1
            )
        formatted_people.append(
            {
                "person_id": pid,
                "event_count": sess["event_count"],
                "zones_visited": sess["zones_visited"],
                "dwell_seconds": dwell_s,
                "first_seen": sess["first_seen"].isoformat() if sess["first_seen"] else None,
                "last_seen": sess["last_seen"].isoformat() if sess["last_seen"] else None,
            }
        )

    peak_hour = (
        max(hourly_buckets.items(), key=lambda item: item[1])[0]
        if hourly_buckets
        else None
    )
    most_active_zone = zone_counts.most_common(1)[0][0] if zone_counts else None

    return {
        "window_hours": hours,
        "total_events_analyzed": len(events),
        "unique_people_tracked": len(formatted_people),
        "most_active_zone": most_active_zone,
        "peak_hour_utc": peak_hour,
        "zone_activity": dict(zone_counts),
        "event_type_breakdown": dict(event_type_counts),
        "hourly_activity": dict(sorted(hourly_buckets.items())),
        "recent_transitions": transitions[-10:],
        "person_profiles": formatted_people[:30],
    }


def _fetch_numeric_series(
    db: Session, device_id: str, limit_per_sensor: int = 30
) -> dict[str, list[tuple[datetime, float]]]:
    rows = (
        db.query(Sensor.sensor_type, SensorReading.recorded_at, SensorReading.reading_value)
        .join(SensorReading, Sensor.sensor_id == SensorReading.sensor_id)
        .filter(
            Sensor.device_id == device_id,
            Sensor.is_active.is_(True),
            SensorReading.reading_value.isnot(None),
        )
        .order_by(SensorReading.recorded_at.desc(), SensorReading.reading_id.desc())
        .limit(limit_per_sensor * 8)
        .all()
    )
    series: dict[str, list[tuple[datetime, float]]] = defaultdict(list)
    for stype, ts, val in rows:
        if len(series[stype]) < limit_per_sensor and val is not None:
            series[stype].append((ts, float(val)))

    # Reverse each series to chronological order (oldest -> newest)
    for stype in series:
        series[stype].reverse()
    return series


DOMAIN_THRESHOLDS = {
    "temperature": (10.0, 35.0, "°C"),
    "humidity": (15.0, 85.0, "%"),
    "gas": (0.0, 1800.0, "ADC"),
    "dust": (0.0, 1800.0, "ADC"),
    "sound": (0.0, 2500.0, "ADC"),
}


def detect_anomalies(db: Session, device_id: str = "ESP32-SENTRA") -> dict[str, Any]:
    """Run statistical z-score + domain-threshold + cross-modal anomaly detection."""
    series_map = _fetch_numeric_series(db, device_id)
    anomalies: list[dict[str, Any]] = []

    for metric, points in series_map.items():
        if not points:
            continue
        values = [v for _, v in points]
        latest_ts, latest_val = points[-1]

        if len(values) >= 4:
            baseline = values[:-1]
            mean = sum(baseline) / len(baseline)
            variance = sum((x - mean) ** 2 for x in baseline) / len(baseline)
            std = math.sqrt(variance)
            z_score = round((latest_val - mean) / std, 2) if std > 1e-6 else 0.0
        else:
            mean = sum(values) / len(values)
            z_score = 0.0

        bounds = DOMAIN_THRESHOLDS.get(metric)
        threshold_breach = False
        if bounds is not None:
            low, high, unit = bounds
            if latest_val < low or latest_val > high:
                threshold_breach = True
                anomalies.append(
                    {
                        "metric": metric,
                        "type": "threshold_breach",
                        "severity": "critical" if metric in {"gas", "dust"} else "warning",
                        "current_value": round(latest_val, 2),
                        "baseline_mean": round(mean, 2),
                        "z_score": z_score,
                        "unit": unit,
                        "detected_at": latest_ts.isoformat() if latest_ts else None,
                        "reason": f"{metric} reading ({latest_val:.1f} {unit}) outside safe bounds [{low}, {high}].",
                    }
                )

        if abs(z_score) >= 2.0 and not threshold_breach:
            anomalies.append(
                {
                    "metric": metric,
                    "type": "statistical_spike",
                    "severity": "warning",
                    "current_value": round(latest_val, 2),
                    "baseline_mean": round(mean, 2),
                    "z_score": z_score,
                    "unit": DOMAIN_THRESHOLDS.get(metric, (0, 0, ""))[2],
                    "detected_at": latest_ts.isoformat() if latest_ts else None,
                    "reason": f"Statistical deviation detected (z-score={z_score} vs baseline mean {mean:.2f}).",
                }
            )

    env_state = build_environment_state()
    for alert in env_state.get("alerts", []):
        if alert["code"] == "motion_vision_mismatch":
            anomalies.append(
                {
                    "metric": "motion_vs_camera",
                    "type": "cross_modal_mismatch",
                    "severity": alert["severity"],
                    "current_value": 1,
                    "baseline_mean": 0,
                    "z_score": None,
                    "unit": "boolean",
                    "detected_at": env_state["updated_at"],
                    "reason": alert["message"],
                }
            )

    return {
        "device_id": device_id,
        "anomaly_count": len(anomalies),
        "status": "anomalies_detected" if anomalies else "normal",
        "anomalies": anomalies,
    }


def predict_trends(
    db: Session, device_id: str = "ESP32-SENTRA", horizon_minutes: int = 30
) -> dict[str, Any]:
    """Compute EWMA + linear regression forecasts for environmental metrics and occupancy."""
    series_map = _fetch_numeric_series(db, device_id)
    forecasts: dict[str, Any] = {}

    for metric, points in series_map.items():
        values = [v for _, v in points]
        if not values:
            continue

        # EWMA smoothing
        alpha = 0.35
        ewma = values[0]
        for val in values[1:]:
            ewma = alpha * val + (1.0 - alpha) * ewma

        n = len(values)
        if n >= 2:
            xs = list(range(n))
            mean_x = sum(xs) / n
            mean_y = sum(values) / n
            denom = sum((x - mean_x) ** 2 for x in xs)
            slope = (
                sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, values)) / denom
                if denom > 0
                else 0.0
            )
            # Project forward conservatively (3 steps ahead)
            projected = ewma + slope * 3.0
        else:
            slope = 0.0
            projected = ewma

        direction = "stable"
        if slope > 0.15:
            direction = "rising"
        elif slope < -0.15:
            direction = "falling"

        forecasts[metric] = {
            "current": round(values[-1], 2),
            "ewma": round(ewma, 2),
            "predicted_value": round(projected, 2),
            "slope_per_reading": round(slope, 3),
            "trend": direction,
            "sample_count": n,
        }

    # Short-term occupancy likelihood from recent person/motion events
    recent_cutoff = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=30)
    recent_person_events = (
        db.query(Event)
        .filter(
            Event.event_type.in_(["person_detected", "zone_transition"]),
            (Event.timestamp >= recent_cutoff) | (Event.timestamp.is_(None)),
        )
        .count()
    )
    env_state = build_environment_state()
    current_people = env_state["occupancy"]["total_people"]
    motion_active = bool(env_state["environment"].get("motion_active"))

    occupancy_score = min(
        1.0,
        round(
            0.25 * min(1, current_people)
            + 0.35 * (1.0 if motion_active else 0.0)
            + 0.40 * min(1.0, recent_person_events / 5.0),
            2,
        ),
    )

    return {
        "device_id": device_id,
        "horizon_minutes": horizon_minutes,
        "environmental_forecasts": forecasts,
        "occupancy_prediction": {
            "current_people": current_people,
            "recent_30m_activity_events": recent_person_events,
            "expected_occupancy_probability": occupancy_score,
            "outlook": (
                "high_activity"
                if occupancy_score >= 0.65
                else ("moderate_activity" if occupancy_score >= 0.3 else "quiet")
            ),
        },
    }
