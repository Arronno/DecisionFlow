"""Operator-authenticated project-filtered local document retrieval."""

from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from pydantic import Field

from decisionflow.api.projects import database_for
from decisionflow.domain.research import Contract
from decisionflow.knowledge.errors import DocumentError
from decisionflow.knowledge.retrieval import RetrievalService
from decisionflow.services.runs import ScopedNotFound

router = APIRouter(prefix="/api/v1/projects/{project_id}/knowledge", tags=["knowledge"])


class SearchInput(Contract):
    query: str = Field(min_length=1, max_length=1000)
    document_ids: tuple[UUID, ...] = Field(default=(), max_length=16)
    top_k: int | None = Field(default=None, ge=1, le=12)


@router.post("/search")
async def search(project_id: UUID, payload: SearchInput, request: Request) -> dict[str, object]:
    database = database_for(request)
    service: RetrievalService = request.app.state.knowledge
    try:
        hits = await service.search(
            project_id, payload.query, document_ids=payload.document_ids, top_k=payload.top_k
        )
    except ScopedNotFound:
        raise HTTPException(404, "Project or document not found") from None
    except DocumentError as exc:
        raise HTTPException(exc.status, exc.category) from None
    return {
        "hits": [hit.model_dump(mode="json") for hit in hits],
        "min_score": database.settings.knowledge_min_score,
        "score_kind": "cosine_similarity",
        "semantic_support_verified": False,
    }
