"""Retrieval-Augmented Generation (RAG) engine indexing SENTRA telemetry, events, incidents, and policies."""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from sqlalchemy.orm import Session

from models.event import Event
from models.room import Room
from services.mongo_service import mongo_repo

TOKEN_RE = re.compile(r"[a-z0-9_]+")

STATIC_KNOWLEDGE_DOCS = [
    {
        "chunk_id": "kb:thresholds",
        "source_type": "knowledge_base",
        "title": "SENTRA Environmental Thresholds & Sensor Reference",
        "text": (
            "SENTRA monitors temperature via DHT22 (safe indoor range 16C to 35C), "
            "humidity via DHT22 (comfortable 30% to 75%), light via LDR binary signal, "
            "motion via PIR sensor in Zone A Entrance, distance via VL53L0X ToF in cm, "
            "sound via MAX4466 raw ADC (loud >= 2500), air quality gas via MQ sensor raw ADC "
            "(poor >= 1800, moderate >= 1000), and particulate dust via Sharp GP2Y1010AU0F raw ADC (poor >= 1800)."
        ),
        "metadata": {"topic": "sensors"},
    },
    {
        "chunk_id": "kb:perception",
        "source_type": "knowledge_base",
        "title": "SENTRA Cross-Modal Perception & Anomaly Rules",
        "text": (
            "Cross-modal perception combines YOLOv8n + BoT-SORT visual detections with ESP32 sensors. "
            "If PIR motion is active while camera sees zero people during live streaming, SENTRA raises "
            "a motion_vision_mismatch warning. Statistical spikes are flagged when |z-score| >= 2.0."
        ),
        "metadata": {"topic": "anomalies"},
    },
]


def _tokenize(text: str) -> list[str]:
    return TOKEN_RE.findall(text.lower())


@dataclass
class RagChunk:
    chunk_id: str
    source_type: str
    title: str
    text: str
    metadata: dict[str, Any] = field(default_factory=dict)
    tokens: list[str] = field(default_factory=list)


class RagIndex:
    """In-memory + MongoDB-backed TF-IDF hybrid retriever over SENTRA data sources."""

    def __init__(self) -> None:
        self.custom_collection = mongo_repo.db["rag_documents"]

    def add_custom_document(
        self, title: str, content: str, tags: list[str] | None = None
    ) -> dict[str, Any]:
        doc = {
            "title": title.strip(),
            "text": content.strip(),
            "tags": [t.strip().lower() for t in (tags or []) if t.strip()],
            "created_at": datetime.now(timezone.utc),
        }
        res = self.custom_collection.insert_one(doc)
        return {"id": str(res.inserted_id), "title": doc["title"], "tags": doc["tags"]}

    def collect_chunks(self, db: Session) -> list[RagChunk]:
        chunks: list[RagChunk] = []

        for kb in STATIC_KNOWLEDGE_DOCS:
            chunks.append(
                RagChunk(
                    chunk_id=kb["chunk_id"],
                    source_type=kb["source_type"],
                    title=kb["title"],
                    text=kb["text"],
                    metadata=kb["metadata"],
                    tokens=_tokenize(f"{kb['title']} {kb['text']}"),
                )
            )

        # Rooms / Zones
        for room in db.query(Room).all():
            text = (
                f"Zone {room.zone_code} ({room.name}) located on floor {room.floor} "
                f"with capacity {room.capacity} people."
            )
            chunks.append(
                RagChunk(
                    chunk_id=f"room:{room.zone_code}",
                    source_type="postgresql_room",
                    title=f"Zone {room.zone_code} - {room.name}",
                    text=text,
                    metadata={"zone_code": room.zone_code, "room_id": room.room_id},
                    tokens=_tokenize(text),
                )
            )

        # Recent Events (PostgreSQL)
        events = (
            db.query(Event)
            .order_by(Event.timestamp.desc(), Event.id.desc())
            .limit(100)
            .all()
        )
        for ev in events:
            ts = ev.timestamp.isoformat() if ev.timestamp else "unknown time"
            text = (
                f"Event #{ev.id} type {ev.event_type} severity {ev.severity or 'normal'} "
                f"at {ev.location or 'unknown location'} person {ev.person_id} "
                f"on {ts}: {ev.description or ''}"
            )
            chunks.append(
                RagChunk(
                    chunk_id=f"event:{ev.id}",
                    source_type="postgresql_event",
                    title=f"Event #{ev.id}: {ev.event_type}",
                    text=text,
                    metadata={
                        "event_id": ev.id,
                        "event_type": ev.event_type,
                        "location": ev.location,
                        "person_id": ev.person_id,
                        "severity": ev.severity or "normal",
                    },
                    tokens=_tokenize(text),
                )
            )

        # MongoDB Incident Reports
        for inc in mongo_repo.list_incidents(limit=50):
            ev_text = " ".join(
                f"{item.get('source', '')}: {item.get('summary', '')}"
                for item in inc.get("evidence_items", [])
            )
            text = (
                f"Incident {inc['title']} severity {inc['severity']} zone {inc['zone_code']} "
                f"status {inc['status']}. {ev_text}"
            )
            chunks.append(
                RagChunk(
                    chunk_id=f"incident:{inc['id']}",
                    source_type="mongodb_incident",
                    title=f"Incident: {inc['title']}",
                    text=text,
                    metadata={"zone_code": inc["zone_code"], "severity": inc["severity"]},
                    tokens=_tokenize(text),
                )
            )

        # Custom ingested documents
        for doc in self.custom_collection.find({}).limit(100):
            cid = str(doc["_id"])
            text = f"{doc.get('title', '')} {doc.get('text', '')}"
            chunks.append(
                RagChunk(
                    chunk_id=f"custom:{cid}",
                    source_type="custom_knowledge",
                    title=doc.get("title", "Custom Document"),
                    text=doc.get("text", ""),
                    metadata={"tags": doc.get("tags", [])},
                    tokens=_tokenize(text),
                )
            )

        return chunks

    def search(
        self,
        query: str,
        db: Session,
        top_k: int = 5,
        source_filter: str | None = None,
    ) -> list[dict[str, Any]]:
        chunks = self.collect_chunks(db)
        if source_filter:
            chunks = [c for c in chunks if c.source_type == source_filter]
        if not chunks:
            return []

        q_tokens = _tokenize(query)
        if not q_tokens:
            return []

        n_docs = len(chunks)
        df: Counter[str] = Counter()
        for c in chunks:
            for term in set(c.tokens):
                df[term] += 1

        def tfidf_vec(tokens: list[str]) -> dict[str, float]:
            tf = Counter(tokens)
            total = max(1, len(tokens))
            vec: dict[str, float] = {}
            for term, count in tf.items():
                idf = math.log((1.0 + n_docs) / (1.0 + df.get(term, 0))) + 1.0
                vec[term] = (count / total) * idf
            return vec

        q_vec = tfidf_vec(q_tokens)
        q_norm = math.sqrt(sum(v * v for v in q_vec.values())) or 1.0
        q_lower = query.lower()

        scored: list[tuple[float, RagChunk]] = []
        for chunk in chunks:
            d_vec = tfidf_vec(chunk.tokens)
            dot = sum(q_vec[t] * d_vec.get(t, 0.0) for t in q_vec)
            d_norm = math.sqrt(sum(v * v for v in d_vec.values())) or 1.0
            cosine = dot / (q_norm * d_norm)

            # Exact entity/phrase boost (e.g., "zone a", "person 1", "temperature")
            boost = 0.0
            for term in set(q_tokens):
                if len(term) >= 3 and term in chunk.text.lower():
                    boost += 0.05
            if "zone" in q_lower and chunk.metadata.get("zone_code"):
                if f"zone {chunk.metadata['zone_code'].lower()}" in q_lower:
                    boost += 0.20

            score = round(cosine + boost, 4)
            if score > 0.01:
                scored.append((score, chunk))

        scored.sort(key=lambda item: item[0], reverse=True)
        return [
            {
                "chunk_id": chunk.chunk_id,
                "source_type": chunk.source_type,
                "title": chunk.title,
                "score": score,
                "snippet": chunk.text[:260],
                "metadata": chunk.metadata,
            }
            for score, chunk in scored[:top_k]
        ]


rag_index = RagIndex()
