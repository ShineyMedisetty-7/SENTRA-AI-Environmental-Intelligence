"""REST API endpoints for Behavioral Intelligence, Anomaly Detection, and Forecasting."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from database import get_db
from services.intelligence import analyze_behavior, detect_anomalies, predict_trends

router = APIRouter(prefix="/intelligence", tags=["Behavioral Intelligence & Prediction"])


@router.get("/behavior")
def get_behavioral_insights(
    hours: int = Query(default=24, ge=1, le=168),
    db: Session = Depends(get_db),
):
    return {"status": "success", **analyze_behavior(db, hours=hours)}


@router.get("/anomalies")
def get_anomalies(
    device_id: str = Query(default="ESP32-SENTRA", max_length=64),
    db: Session = Depends(get_db),
):
    return {"status": "success", **detect_anomalies(db, device_id=device_id)}


@router.get("/predict")
def get_predictions(
    device_id: str = Query(default="ESP32-SENTRA", max_length=64),
    horizon_minutes: int = Query(default=30, ge=5, le=240),
    db: Session = Depends(get_db),
):
    return {
        "status": "success",
        **predict_trends(db, device_id=device_id, horizon_minutes=horizon_minutes),
    }
