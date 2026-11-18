"""Small execution boundaries for the offline research graph."""

from collections.abc import Mapping
from typing import Literal, Protocol
from uuid import UUID

from pydantic import Field, JsonValue

from decisionflow.domain.research import (
    Contract,
    EvidenceRef,
    ResearchError,
    SourceReference,
    ToolRequest,
)

Role = Literal["planner", "analysis", "verification", "synthesis"]
Scenario = Literal["complete", "partial", "repair", "contradictory", "insufficient"]


class ExecutionScope(Contract):
    project_id: UUID
    thread_id: UUID
    run_id: UUID

    @property
    def checkpoint_key(self) -> str:
        return f"{self.project_id}:{self.thread_id}:{self.run_id}"


class WorkflowLimits(Contract):
    max_role_calls: int = Field(default=12, ge=1, le=100)
    max_tool_calls: int = Field(default=8, ge=0, le=32)
    max_research_rounds: int = Field(default=1, ge=0, le=3)
    node_timeout_seconds: float = Field(default=60, gt=0, le=300)
    active_deadline_seconds: float = Field(default=600, gt=0, le=600)


class EvidenceBatch(Contract):
    evidence: tuple[EvidenceRef, ...] = Field(default=(), max_length=64)
    references: tuple[SourceReference, ...] = Field(default=(), max_length=32)
    errors: tuple[ResearchError, ...] = Field(default=(), max_length=8)


class ResearchRoles(Protocol):
    async def invoke(
        self, role: Role, context: Mapping[str, JsonValue], *, repair: bool = False
    ) -> object: ...


class ResearchTools(Protocol):
    async def collect(
        self, requests: tuple[ToolRequest, ...], *, research_round: int
    ) -> EvidenceBatch: ...
    async def snapshots(self, source_ids: tuple[UUID, ...]) -> Mapping[UUID, str]: ...
