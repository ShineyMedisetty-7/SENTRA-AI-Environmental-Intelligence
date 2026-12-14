"""MongoDB service: schema modeling, indexing, embedding vs referencing, CRUD, and aggregations."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

import mongomock
from bson import ObjectId
from pydantic import BaseModel, Field
from pymongo import ASCENDING, DESCENDING, TEXT, MongoClient

from core.config import settings
from core.sanitizer import sanitize_plain_text

logger = logging.getLogger(__name__)


# Schema Models (Embedding vs Referencing)
# - Embedded subdocuments: evidence_items[], steps[], tools_used[] live inside the parent document
#   for single-query retrieval.
# - Referenced identifiers: source_event_id (PostgreSQL Event ID), zone_code (PostgreSQL Room),
#   and trace_id (MongoDB ObjectId string referencing ai_agent_traces._id).
class EmbeddedEvidenceItem(BaseModel):
    source: str = Field(min_length=1, max_length=64)
    summary: str = Field(min_length=1, max_length=500)
    captured_at: str | None = None


class IncidentReportCreate(BaseModel):
    title: str = Field(min_length=3, max_length=160)
    severity: Literal["low", "medium", "high", "critical"] = "medium"
    zone_code: str = Field(default="A", max_length=32)  # Referenced PostgreSQL room code
    source_event_id: int | None = Field(default=None, ge=1)  # Referenced PostgreSQL Event.id
    trace_id: str | None = Field(default=None, max_length=64)  # Referenced MongoDB trace _id
    status: Literal["open", "investigating", "resolved"] = "open"
    tags: list[str] = Field(default_factory=list, max_length=12)
    evidence_items: list[EmbeddedEvidenceItem] = Field(default_factory=list)


class IncidentReportUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=3, max_length=160)
    severity: Literal["low", "medium", "high", "critical"] | None = None
    status: Literal["open", "investigating", "resolved"] | None = None
    tags: list[str] | None = None
    evidence_items: list[EmbeddedEvidenceItem] | None = None


def _serialize_doc(doc: dict[str, Any]) -> dict[str, Any]:
    out = dict(doc)
    if "_id" in out:
        out["id"] = str(out.pop("_id"))
    for key, val in list(out.items()):
        if isinstance(val, datetime):
            out[key] = val.isoformat()
    return out


class MongoRepository:
    """Manages SENTRA's MongoDB collections, indexes, CRUD, and aggregation pipelines."""

    def __init__(self, uri: str, db_name: str) -> None:
        self.uri = uri
        self.db_name = db_name
        self.backend = "mongomock"
        self.client = self._connect(uri)
        self.db = self.client[db_name]
        self.traces = self.db["ai_agent_traces"]
        self.incidents = self.db["incident_reports"]
        self.daily_metrics = self.db["daily_metric_snapshots"]
        self._ensure_indexes_and_validators()

    def _connect(self, uri: str):
        try:
            client = MongoClient(uri, serverSelectionTimeoutMS=500)
            client.admin.command("ping")
            self.backend = "mongodb"
            return client
        except Exception:
            logger.info(
                "MongoDB daemon unreachable at %s; using mongomock fallback.", uri
            )
            self.backend = "mongomock"
            return mongomock.MongoClient()

    def _ensure_indexes_and_validators(self) -> None:
        # 1. AI Agent Traces: query by mode+date, event_id, and TTL expiration (30 days)
        self.traces.create_index([("created_at", DESCENDING)], name="idx_traces_created")
        self.traces.create_index(
            [("mode", ASCENDING), ("created_at", DESCENDING)],
            name="idx_traces_mode_created",
        )
        self.traces.create_index([("event_id", ASCENDING)], name="idx_traces_event_id")
        self.traces.create_index(
            [("expires_at", ASCENDING)],
            name="idx_traces_ttl",
            expireAfterSeconds=0,
        )

        # 2. Incident Reports: compound status+severity, referenced zone/event, and text search
        self.incidents.create_index(
            [("status", ASCENDING), ("severity", ASCENDING), ("created_at", DESCENDING)],
            name="idx_incidents_status_sev_created",
        )
        self.incidents.create_index(
            [("zone_code", ASCENDING)], name="idx_incidents_zone"
        )
        self.incidents.create_index(
            [("source_event_id", ASCENDING)], name="idx_incidents_event_ref"
        )
        if self.backend == "mongodb":
            self.incidents.create_index(
                [("title", TEXT), ("tags", TEXT)], name="idx_incidents_text"
            )
            # Apply MongoDB JSON Schema validation when connected to real mongod
            try:
                if "incident_reports" not in self.db.list_collection_names():
                    self.db.create_collection(
                        "incident_reports",
                        validator={
                            "$jsonSchema": {
                                "bsonType": "object",
                                "required": ["title", "severity", "status", "created_at"],
                                "properties": {
                                    "title": {"bsonType": "string", "minLength": 3},
                                    "severity": {
                                        "enum": ["low", "medium", "high", "critical"]
                                    },
                                    "status": {
                                        "enum": ["open", "investigating", "resolved"]
                                    },
                                },
                            }
                        },
                    )
            except Exception:
                pass

        # 3. Daily Metric Snapshots
        self.daily_metrics.create_index(
            [("date_key", DESCENDING)], unique=True, name="idx_daily_metrics_date"
        )

    def health(self) -> dict[str, Any]:
        return {
            "backend": self.backend,
            "database": self.db_name,
            "indexes": {
                "ai_agent_traces": list(self.traces.index_information().keys()),
                "incident_reports": list(self.incidents.index_information().keys()),
            },
        }

    # --- AI Trace persistence (embedded steps & tools_used) ---
    def save_ai_trace(self, trace_doc: dict[str, Any]) -> str:
        now = datetime.now(timezone.utc)
        doc = {
            **trace_doc,
            "created_at": now,
            "expires_at": now + timedelta(days=30),
        }
        result = self.traces.insert_one(doc)
        return str(result.inserted_id)

    def list_ai_traces(self, limit: int = 20) -> list[dict[str, Any]]:
        cursor = self.traces.find({}).sort("created_at", DESCENDING).limit(limit)
        return [_serialize_doc(doc) for doc in cursor]

    # --- Incident Report CRUD ---
    def create_incident(self, payload: IncidentReportCreate, created_by: str) -> dict[str, Any]:
        now = datetime.now(timezone.utc)
        doc = {
            "title": sanitize_plain_text(payload.title) or payload.title.strip(),
            "severity": payload.severity,
            "zone_code": payload.zone_code.upper(),
            "source_event_id": payload.source_event_id,
            "trace_id": payload.trace_id,
            "status": payload.status,
            "tags": [sanitize_plain_text(t).lower() for t in payload.tags if t.strip()],
            "evidence_items": [
                {
                    "source": sanitize_plain_text(item.source) or item.source,
                    "summary": sanitize_plain_text(item.summary) or item.summary,
                    "captured_at": item.captured_at,
                }
                for item in payload.evidence_items
            ],
            "created_by": created_by,
            "created_at": now,
            "updated_at": now,
        }
        res = self.incidents.insert_one(doc)
        created = self.incidents.find_one({"_id": res.inserted_id})
        return _serialize_doc(created)

    def list_incidents(
        self,
        severity: str | None = None,
        status_filter: str | None = None,
        zone_code: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        query: dict[str, Any] = {}
        if severity:
            query["severity"] = severity.lower()
        if status_filter:
            query["status"] = status_filter.lower()
        if zone_code:
            query["zone_code"] = zone_code.upper()
        cursor = self.incidents.find(query).sort("created_at", DESCENDING).limit(limit)
        return [_serialize_doc(doc) for doc in cursor]

    def get_incident(
        self, incident_id: str, resolve_refs: bool = False
    ) -> dict[str, Any] | None:
        if not ObjectId.is_valid(incident_id):
            return None
        doc = self.incidents.find_one({"_id": ObjectId(incident_id)})
        if not doc:
            return None
        out = _serialize_doc(doc)
        if resolve_refs and out.get("trace_id") and ObjectId.is_valid(out["trace_id"]):
            trace_doc = self.traces.find_one({"_id": ObjectId(out["trace_id"])})
            out["referenced_trace"] = _serialize_doc(trace_doc) if trace_doc else None
        return out

    def update_incident(
        self, incident_id: str, payload: IncidentReportUpdate
    ) -> dict[str, Any] | None:
        if not ObjectId.is_valid(incident_id):
            return None
        updates = payload.model_dump(exclude_unset=True)
        if "evidence_items" in updates and updates["evidence_items"] is not None:
            updates["evidence_items"] = [
                item.model_dump() if hasattr(item, "model_dump") else item
                for item in updates["evidence_items"]
            ]
        updates["updated_at"] = datetime.now(timezone.utc)
        res = self.incidents.update_one(
            {"_id": ObjectId(incident_id)}, {"$set": updates}
        )
        if res.matched_count == 0:
            return None
        return self.get_incident(incident_id)

    def delete_incident(self, incident_id: str) -> bool:
        if not ObjectId.is_valid(incident_id):
            return False
        res = self.incidents.delete_one({"_id": ObjectId(incident_id)})
        return res.deleted_count > 0

    # --- Aggregation Pipelines ---
    def aggregate_analytics(self) -> dict[str, Any]:
        """Run MongoDB aggregation pipelines for incident severity & AI tool usage analytics."""
        severity_pipeline = [
            {"$match": {"status": {"$in": ["open", "investigating", "resolved"]}}},
            {
                "$group": {
                    "_id": {"severity": "$severity", "zone_code": "$zone_code"},
                    "count": {"$sum": 1},
                    "avg_evidence_items": {"$avg": {"$size": "$evidence_items"}},
                }
            },
            {"$sort": {"count": -1}},
            {
                "$project": {
                    "_id": 0,
                    "severity": "$_id.severity",
                    "zone_code": "$_id.zone_code",
                    "count": 1,
                    "avg_evidence_items": 1,
                }
            },
        ]

        tool_usage_pipeline = [
            {"$unwind": "$tools_used"},
            {
                "$group": {
                    "_id": "$tools_used",
                    "invocations": {"$sum": 1},
                    "last_used": {"$max": "$created_at"},
                }
            },
            {"$sort": {"invocations": -1}},
            {
                "$project": {
                    "_id": 0,
                    "tool": "$_id",
                    "invocations": 1,
                    "last_used": 1,
                }
            },
        ]

        by_severity_zone = list(self.incidents.aggregate(severity_pipeline))
        tool_usage = [
            _serialize_doc(item) for item in self.traces.aggregate(tool_usage_pipeline)
        ]

        return {
            "backend": self.backend,
            "incidents_by_severity_zone": by_severity_zone,
            "ai_tool_usage": tool_usage,
        }

    def upsert_daily_metric_snapshot(self, date_key: str, summary: dict[str, Any]) -> None:
        self.daily_metrics.update_one(
            {"date_key": date_key},
            {
                "$set": {
                    "date_key": date_key,
                    "summary": summary,
                    "updated_at": datetime.now(timezone.utc),
                }
            },
            upsert=True,
        )


mongo_repo = MongoRepository(settings.mongo_uri, settings.mongo_db_name)
