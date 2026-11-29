"""Operator-only candidate/decision foundations and scoped continuity reads."""

from typing import Any
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request
from sqlalchemy import select

from decisionflow.api.projects import database_for
from decisionflow.persistence.models import (
    ConversationSummary,
    ConversationTurn,
    Memory,
    MemoryDecision,
    Project,
    Thread,
)
from decisionflow.services import memory
from decisionflow.services.reviews import REPORT_REVISION
from decisionflow.services.runs import RunConflict, ScopedNotFound

router = APIRouter(prefix="/api/v1/projects/{project_id}", tags=["memory and context"])


def candidate(item: Memory, decision: MemoryDecision | None = None) -> dict[str, Any]:
    return {
        "id": str(item.id),
        "kind": item.kind,
        "content": item.content,
        "source_run_id": str(item.source_run_id) if item.source_run_id else None,
        "source_report_revision": (item.source_report_revision or REPORT_REVISION)
        if item.source_run_id
        else None,
        "supersedes_id": str(item.supersedes_id) if item.supersedes_id else None,
        "created_at": item.created_at,
        "decision": decision.decision if decision else "pending",
        "approval": {
            "id": str(decision.id),
            "actor": decision.actor,
            "reason": decision.reason,
            "created_at": decision.created_at,
        }
        if decision
        else None,
    }


@router.post("/memories", status_code=201)
async def propose(
    project_id: UUID, payload: memory.MemoryInput, request: Request
) -> dict[str, Any]:
    try:
        item = await memory.propose(database_for(request), project_id, payload)
    except ScopedNotFound:
        raise HTTPException(404, "Project or provenance not found") from None
    except RunConflict as exc:
        raise HTTPException(409, str(exc)) from None
    async with database_for(request).sessions() as session:
        decision = await session.scalar(
            select(MemoryDecision).where(MemoryDecision.memory_id == item.id)
        )
    return candidate(item, decision)


@router.post("/memories/{memory_id}/decision")
async def decide(
    project_id: UUID, memory_id: UUID, payload: memory.DecisionInput, request: Request
) -> dict[str, Any]:
    try:
        decision = await memory.decide(database_for(request), project_id, memory_id, payload)
    except ScopedNotFound:
        raise HTTPException(404, "Memory not found") from None
    except RunConflict as exc:
        raise HTTPException(409, str(exc)) from None
    return {"id": str(decision.id), "memory_id": str(memory_id), "decision": decision.decision}


@router.get("/memories")
async def listing(
    project_id: UUID,
    request: Request,
    offset: int = Query(0, ge=0),
    limit: int = Query(20, ge=1, le=100),
) -> dict[str, Any]:
    async with database_for(request).sessions() as session:
        if await session.get(Project, project_id) is None:
            raise HTTPException(404, "Project not found")
        rows = (
            await session.execute(
                select(Memory, MemoryDecision)
                .outerjoin(MemoryDecision, MemoryDecision.memory_id == Memory.id)
                .where(Memory.project_id == project_id)
                .order_by(Memory.created_at, Memory.id)
                .offset(offset)
                .limit(limit)
            )
        ).all()
        active_ids = set(
            (
                await session.scalars(
                    memory.active_query(project_id)
                    .where(Memory.id.in_([m.id for m, _ in rows]))
                    .with_only_columns(Memory.id)
                )
            ).all()
        )
    return {
        "items": [{**candidate(m, d), "active": m.id in active_ids} for m, d in rows],
        "offset": offset,
        "limit": limit,
    }


@router.get("/threads/{thread_id}/context")
async def continuity(
    project_id: UUID,
    thread_id: UUID,
    request: Request,
    after: int = Query(0, ge=0),
    limit: int = Query(20, ge=1, le=100),
) -> dict[str, Any]:
    async with database_for(request).sessions() as session:
        if (
            await session.scalar(
                select(Thread.id).where(Thread.id == thread_id, Thread.project_id == project_id)
            )
            is None
        ):
            raise HTTPException(404, "Thread not found")
        turns = (
            await session.scalars(
                select(ConversationTurn)
                .where(
                    ConversationTurn.project_id == project_id,
                    ConversationTurn.thread_id == thread_id,
                    ConversationTurn.sequence > after,
                )
                .order_by(ConversationTurn.sequence)
                .limit(limit)
            )
        ).all()
        summaries = (
            await session.scalars(
                select(ConversationSummary)
                .where(
                    ConversationSummary.project_id == project_id,
                    ConversationSummary.thread_id == thread_id,
                )
                .order_by(ConversationSummary.version.desc())
                .limit(limit)
            )
        ).all()
    return {
        "turns": [
            {
                "sequence": t.sequence,
                "run_id": str(t.run_id),
                "user": t.user_text,
                "assistant": t.assistant_text,
            }
            for t in turns
        ],
        "summaries": [
            {
                "id": str(s.id),
                "version": s.version,
                "through_sequence": s.through_sequence,
                "content": s.content,
                "lossy": True,
            }
            for s in summaries
        ],
    }
