"""Explicit operator decisions; research output never promotes itself to memory."""

import re
from typing import Literal, Self
from uuid import UUID

from pydantic import Field, JsonValue, field_validator, model_validator
from sqlalchemy import Select, exists, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from decisionflow.domain.research import Contract
from decisionflow.persistence.database import Database
from decisionflow.persistence.models import Memory, MemoryDecision, Project, Run
from decisionflow.services.reviews import REPORT_REVISION, current_revision
from decisionflow.services.runs import RunConflict, ScopedNotFound


class MemoryInput(Contract):
    id: UUID
    kind: Literal["preference", "decision", "research_summary", "recommendation"]
    content: str = Field(min_length=1, max_length=1000)
    source_run_id: UUID | None = None
    supersedes_id: UUID | None = None

    @field_validator("content")
    @classmethod
    def clean(cls, value: str) -> str:
        if not value.strip() or "\x00" in value:
            raise ValueError("Memory content must be nonblank text without NUL")
        return value.strip()

    @model_validator(mode="after")
    def provenance(self) -> Self:
        if (self.kind == "preference") != (self.source_run_id is None):
            raise ValueError(
                "Preferences require direct operator input; other kinds require a report"
            )
        if self.id == self.supersedes_id:
            raise ValueError("A memory cannot supersede itself")
        return self


class DecisionInput(Contract):
    decision: Literal["approved", "rejected"]
    actor: str = Field(min_length=1, max_length=100)
    reason: str = Field(min_length=1, max_length=1000)

    @field_validator("actor", "reason")
    @classmethod
    def clean(cls, value: str) -> str:
        if not value.strip() or "\x00" in value:
            raise ValueError("Approval metadata must be nonblank text without NUL")
        return value.strip()


def active_query(project_id: UUID) -> Select[Memory, MemoryDecision]:
    successor = aliased(Memory)
    successor_decision = aliased(MemoryDecision)
    return (
        select(Memory, MemoryDecision)
        .join(MemoryDecision, MemoryDecision.memory_id == Memory.id)
        .where(
            Memory.project_id == project_id,
            MemoryDecision.project_id == project_id,
            MemoryDecision.decision == "approved",
            ~exists(
                select(successor.id)
                .join(successor_decision, successor_decision.memory_id == successor.id)
                .where(
                    successor.project_id == project_id,
                    successor.supersedes_id == Memory.id,
                    successor_decision.decision == "approved",
                )
            ),
        )
    )


async def propose(database: Database, project_id: UUID, payload: MemoryInput) -> Memory:
    async with database.sessions.begin() as session:
        if (
            await session.scalar(select(Project).where(Project.id == project_id).with_for_update())
            is None
        ):
            raise ScopedNotFound
        previous = await session.get(Memory, payload.id)
        if previous is not None:
            if previous.project_id != project_id:
                raise ScopedNotFound
            if any(getattr(previous, key) != value for key, value in payload.model_dump().items()):
                raise RunConflict("Memory identifier describes another candidate")
            return previous
        source_revision = None
        if payload.source_run_id is not None:
            run = await session.scalar(
                select(Run).where(Run.id == payload.source_run_id, Run.project_id == project_id)
            )
            if run is None:
                raise ScopedNotFound
            if run.effective_config.get("workflow") != "research" or "report" not in run.result:
                raise RunConflict("Memory provenance requires a research report")
            source_revision = current_revision(run)
        if payload.supersedes_id is not None:
            old = await session.scalar(
                select(Memory).where(
                    Memory.id == payload.supersedes_id, Memory.project_id == project_id
                )
            )
            if old is None:
                raise ScopedNotFound
            if old.kind != payload.kind:
                raise RunConflict("Supersession must preserve memory kind")
        memory = Memory(
            project_id=project_id, source_report_revision=source_revision, **payload.model_dump()
        )
        session.add(memory)
        await session.flush()
        return memory


async def decide(
    database: Database, project_id: UUID, memory_id: UUID, payload: DecisionInput
) -> MemoryDecision:
    async with database.sessions.begin() as session:
        if (
            await session.scalar(select(Project).where(Project.id == project_id).with_for_update())
            is None
        ):
            raise ScopedNotFound
        memory = await session.scalar(
            select(Memory).where(Memory.id == memory_id, Memory.project_id == project_id)
        )
        if memory is None:
            raise ScopedNotFound
        previous = await session.scalar(
            select(MemoryDecision).where(MemoryDecision.memory_id == memory_id)
        )
        if previous is not None:
            if any(getattr(previous, key) != value for key, value in payload.model_dump().items()):
                raise RunConflict("Memory already has an immutable decision")
            return previous
        if payload.decision == "approved":
            if memory.source_run_id is not None:
                run = await session.get(Run, memory.source_run_id, with_for_update=True)
                if run is None or run.status != "approved":
                    raise RunConflict("Unreviewed or rejected reports cannot become active memory")
                if (memory.source_report_revision or REPORT_REVISION) != current_revision(run):
                    raise RunConflict("Memory candidate refers to an earlier report revision")
            if memory.supersedes_id is not None:
                old = (
                    await session.execute(
                        active_query(project_id).where(Memory.id == memory.supersedes_id)
                    )
                ).first()
                if old is None:
                    raise RunConflict("Superseded memory must still be active")
        decision = MemoryDecision(
            project_id=project_id, memory_id=memory.id, **payload.model_dump()
        )
        session.add(decision)
        await session.flush()
        return decision


async def selected(
    session: AsyncSession, project_id: UUID, question: str
) -> list[dict[str, JsonValue]]:
    """Bounded lexical selection, never presents historical research as fresh evidence."""
    rows = (
        await session.execute(
            active_query(project_id)
            .order_by((Memory.kind == "preference").desc(), Memory.created_at.desc(), Memory.id)
            .limit(64)
        )
    ).all()
    words = set(re.findall(r"\w{3,}", question.casefold()))
    ranked = sorted(
        rows,
        key=lambda row: (
            row[0].kind == "preference",
            len(words & set(re.findall(r"\w{3,}", row[0].content.casefold()))),
            row[0].created_at,
        ),
        reverse=True,
    )
    result: list[dict[str, JsonValue]] = []
    for m, d in ranked:
        if m.kind != "preference" and not words & set(re.findall(r"\w{3,}", m.content.casefold())):
            continue
        result.append(
            {
                "id": str(m.id),
                "kind": m.kind,
                "content": m.content,
                "source_run_id": str(m.source_run_id) if m.source_run_id else None,
                "source_report_revision": (m.source_report_revision or REPORT_REVISION)
                if m.source_run_id
                else None,
                "approved_at": d.created_at.isoformat(),
                "approval_id": str(d.id),
                "freshly_verified": False,
            }
        )
        if len(result) == 8:
            break
    return result
