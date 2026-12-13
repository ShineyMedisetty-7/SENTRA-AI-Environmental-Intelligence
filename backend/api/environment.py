"""Unified environmental perception and Digital Twin synchronization REST API."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel, Field

from api.ws import ws_manager
from services.perception import build_environment_state, get_twin_objects, save_twin_objects

router = APIRouter(prefix="/environment", tags=["Environmental Perception & Digital Twin"])


class TwinObjectModel(BaseModel):
    id: int | str
    kind: Literal["chair", "table", "person", "sensor", "object"] = "chair"
    x: float = Field(ge=-5.0, le=5.0)
    z: float = Field(ge=-4.0, le=4.0)


class TwinObjectsUpdate(BaseModel):
    objects: list[TwinObjectModel] = Field(max_length=100)


@router.get("/state")
def get_environment_state():
    """Return live unified environmental perception + camera occupancy + Digital Twin state."""
    return {"status": "success", **build_environment_state()}


@router.get("/twin-objects")
def read_twin_objects():
    return {"status": "success", "objects": get_twin_objects()}


@router.put("/twin-objects")
def update_twin_objects(payload: TwinObjectsUpdate):
    saved = save_twin_objects([obj.model_dump() for obj in payload.objects])
    ws_manager.broadcast_sync("twin_objects_update", {"objects": saved})
    return {"status": "success", "objects": saved}
