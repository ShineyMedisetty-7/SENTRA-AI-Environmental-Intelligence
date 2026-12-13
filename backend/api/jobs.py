"""Endpoints to inspect and manually trigger scheduled background jobs."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status

from core.security import require_roles
from models.user import User
from services.scheduler import JOB_FUNCTIONS, JOB_HISTORY, scheduler

router = APIRouter(prefix="/jobs", tags=["Scheduled Jobs"])


@router.get("/status")
def jobs_status():
    scheduled = [
        {
            "id": job.id,
            "next_run_time": job.next_run_time.isoformat() if job.next_run_time else None,
            "trigger": str(job.trigger),
        }
        for job in scheduler.get_jobs()
    ]
    return {
        "status": "running" if scheduler.running else "stopped",
        "registered_jobs": list(JOB_FUNCTIONS.keys()),
        "scheduled": scheduled,
        "history": JOB_HISTORY,
    }


@router.post("/trigger/{job_id}")
def trigger_job(
    job_id: str,
    _: User = Depends(require_roles("admin", "operator")),
):
    fn = JOB_FUNCTIONS.get(job_id)
    if fn is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Job '{job_id}' not found.",
        )
    execution = fn()
    return {"status": "success", "execution": execution}
