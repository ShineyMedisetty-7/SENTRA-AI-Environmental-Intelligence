"""SENTRA AI Assistant & RAG endpoints: multi-step agent, tool calling, RAG search/ingest, and sanitization."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from core.config import settings
from core.sanitizer import sanitize_user_question
from core.security import require_roles
from database import get_db
from models.event import Event
from models.user import User
from services.ai_agent import TOOL_DEFINITIONS, run_sentra_agent
from services.rag_service import rag_index

router = APIRouter(prefix="/ai", tags=["AI Assistant & RAG"])


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=1000)
    event_id: int | None = Field(default=None, ge=1)
    use_external_llm: bool = True


class RagIngestRequest(BaseModel):
    title: str = Field(min_length=2, max_length=160)
    content: str = Field(min_length=5, max_length=5000)
    tags: list[str] = Field(default_factory=list, max_length=10)


@router.get("/health")
def ai_health():
    openai_configured = bool(settings.openai_api_key)
    return {
        "status": "ready",
        "mode": "multi-step-rag-agent-with-structured-outputs",
        "generative_model": openai_configured or True,
        "openai_configured": openai_configured,
        "ollama_model": settings.ollama_model,
        "tools_registered": [t["function"]["name"] for t in TOOL_DEFINITIONS],
    }


@router.post("/ask")
def ask_ai(
    request: AskRequest,
    db: Session = Depends(get_db),
    strict_block: bool = Query(default=False),
):
    sanitized = sanitize_user_question(request.question)
    if not sanitized.cleaned_text:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Enter a non-empty question.",
        )

    if strict_block and sanitized.blocked:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "message": "Potential prompt injection detected.",
                "safety_flags": sanitized.flags,
            },
        )

    if request.event_id is not None:
        selected_event = db.query(Event).filter(Event.id == request.event_id).first()
        if selected_event is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="The selected event was not found.",
            )

    return run_sentra_agent(
        sanitized=sanitized,
        event_id=request.event_id,
        db=db,
        use_external_llm=request.use_external_llm,
    )


@router.get("/rag/search")
def rag_search(
    q: str = Query(min_length=1, max_length=400),
    top_k: int = Query(default=5, ge=1, le=20),
    source_type: str | None = Query(default=None),
    db: Session = Depends(get_db),
):
    results = rag_index.search(
        query=q.strip(), db=db, top_k=top_k, source_filter=source_type
    )
    return {
        "status": "success",
        "query": q.strip(),
        "count": len(results),
        "citations": results,
    }


@router.post("/rag/ingest", status_code=status.HTTP_201_CREATED)
def rag_ingest(
    payload: RagIngestRequest,
    _: User = Depends(require_roles("admin", "operator")),
):
    doc = rag_index.add_custom_document(
        title=payload.title, content=payload.content, tags=payload.tags
    )
    return {"status": "success", "document": doc}
