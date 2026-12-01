"""Bounded MCP inputs and results shared by discovery, server and client."""

import json
from dataclasses import dataclass
from typing import Annotated, Any, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, StringConstraints, model_validator

from decisionflow.domain.research import Abstention, Contract, DraftTicket, Recommendation
from decisionflow.knowledge.retrieval import RetrievalHit

MAX_RESULT_BYTES = 224_000
MAX_CALLS = 8
ToolName = Literal[
    "search_knowledge_base", "retrieve_document", "list_project_decisions", "create_draft_ticket"
]
Failure = Literal["policy_denied", "invalid_tool", "source_unavailable", "timeout"]


class ScopedInput(Contract):
    project_id: UUID


class SearchInput(ScopedInput):
    query: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]
    document_ids: tuple[UUID, ...] = Field(default=(), max_length=16)
    top_k: int = Field(default=4, ge=1, le=4)


class SearchResult(Contract):
    hits: tuple[RetrievalHit, ...] = Field(max_length=4)

    @model_validator(mode="after")
    def exact_offsets(self) -> Self:
        if any(hit.end - hit.start != len(hit.text) for hit in self.hits):
            raise ValueError("Invalid chunk offsets")
        return self


class DocumentInput(ScopedInput):
    document_id: UUID
    page: int | None = Field(default=None, ge=1, le=200)
    section: (
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
        | None
    ) = None


class DocumentResult(Contract):
    document_id: UUID
    snapshot_id: UUID
    filename: str = Field(min_length=1, max_length=255)
    version: int = Field(ge=1)
    excerpt: str = Field(min_length=1, max_length=4000)
    start: int = Field(ge=0)
    end: int = Field(gt=0)
    page: int | None = Field(ge=1, le=200)
    heading: str | None = Field(max_length=200)
    truncated: bool

    @model_validator(mode="after")
    def exact_offsets(self) -> Self:
        if self.end - self.start != len(self.excerpt):
            raise ValueError("Invalid document offsets")
        return self


class DecisionsInput(ScopedInput):
    offset: int = Field(default=0, ge=0, le=1000)
    limit: int = Field(default=8, ge=1, le=8)


class ApprovedDecision(Contract):
    run_id: UUID
    revision: int = Field(ge=1)
    review_id: UUID
    reviewed_at: AwareDatetime
    decision: Annotated[Recommendation | Abstention, Field(discriminator="kind")]


class DecisionsResult(Contract):
    decisions: tuple[ApprovedDecision, ...] = Field(max_length=8)


class TicketInput(ScopedInput):
    run_id: UUID
    revision: int = Field(ge=1, strict=True)
    ticket: DraftTicket
    operation_key: str = Field(pattern=r"^[A-Za-z0-9_-]{1,120}$")


class TicketResult(Contract):
    id: UUID
    run_id: UUID
    revision: int = Field(ge=1)
    review_id: UUID
    ticket: DraftTicket
    created_at: AwareDatetime
    status: Literal["local_draft"] = "local_draft"


class ToolFailure(Contract):
    category: Failure


class MCPToolFailure(ValueError):
    def __init__(self, category: Failure) -> None:
        self.category = category
        super().__init__(category)


@dataclass(frozen=True)
class ToolSpec:
    description: str
    inputs: type[ScopedInput]
    output: type[Contract]


TOOLS: dict[str, ToolSpec] = {
    "create_draft_ticket": ToolSpec(
        "Create a local draft matching an approved report proposal; no external publication.",
        TicketInput,
        TicketResult,
    ),
    "search_knowledge_base": ToolSpec(
        "Search indexed documents in the authorized project.", SearchInput, SearchResult
    ),
    "retrieve_document": ToolSpec(
        "Read a bounded excerpt from a project document.", DocumentInput, DocumentResult
    ),
    "list_project_decisions": ToolSpec(
        "List approved report decisions and their review provenance.",
        DecisionsInput,
        DecisionsResult,
    ),
}


def bounded_result(data: Any) -> None:
    if len(json.dumps(data, ensure_ascii=False, allow_nan=False).encode()) > MAX_RESULT_BYTES:
        raise MCPToolFailure("source_unavailable")
