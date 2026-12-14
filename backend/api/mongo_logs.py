"""MongoDB REST endpoints for Incident Reports CRUD, AI Traces, and Aggregation Pipelines."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status

from core.security import require_roles
from models.user import User
from services.mongo_service import (
    IncidentReportCreate,
    IncidentReportUpdate,
    mongo_repo,
)

router = APIRouter(prefix="/mongo", tags=["MongoDB Audit & Incidents"])


@router.get("/health")
def mongo_health():
    return {"status": "ready", **mongo_repo.health()}


@router.get("/traces")
def list_ai_traces(limit: int = Query(default=20, ge=1, le=100)):
    return {"status": "success", "traces": mongo_repo.list_ai_traces(limit=limit)}


@router.get("/analytics/summary")
def analytics_summary():
    return {"status": "success", **mongo_repo.aggregate_analytics()}


@router.get("/incidents")
def list_incidents(
    severity: str | None = Query(default=None),
    status_filter: str | None = Query(default=None, alias="status"),
    zone_code: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
):
    return {
        "status": "success",
        "incidents": mongo_repo.list_incidents(
            severity=severity,
            status_filter=status_filter,
            zone_code=zone_code,
            limit=limit,
        ),
    }


@router.post("/incidents", status_code=status.HTTP_201_CREATED)
def create_incident(
    payload: IncidentReportCreate,
    current_user: User = Depends(require_roles("admin", "operator")),
):
    created = mongo_repo.create_incident(payload, created_by=current_user.username)
    return {"status": "success", "incident": created}


@router.get("/incidents/{incident_id}")
def get_incident(
    incident_id: str,
    resolve_refs: bool = Query(default=False),
):
    doc = mongo_repo.get_incident(incident_id, resolve_refs=resolve_refs)
    if doc is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Incident report not found."
        )
    return {"status": "success", "incident": doc}


@router.patch("/incidents/{incident_id}")
def update_incident(
    incident_id: str,
    payload: IncidentReportUpdate,
    _: User = Depends(require_roles("admin", "operator")),
):
    updated = mongo_repo.update_incident(incident_id, payload)
    if updated is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Incident report not found."
        )
    return {"status": "success", "incident": updated}


@router.delete("/incidents/{incident_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_incident(
    incident_id: str,
    _: User = Depends(require_roles("admin")),
):
    deleted = mongo_repo.delete_incident(incident_id)
    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Incident report not found."
        )
    return Response(status_code=status.HTTP_204_NO_CONTENT)
