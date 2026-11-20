"""Operator-authenticated, project-scoped research submission and report reads."""

from typing import Any
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from sqlalchemy import select

from decisionflow.api.projects import database_for
from decisionflow.api.runs import Key, RunInput
from decisionflow.domain.research import DecisionBrief
from decisionflow.persistence.database import Database
from decisionflow.persistence.models import Run
from decisionflow.services import runs

router = APIRouter(prefix="/api/v1/research/runs", tags=["research runs"])


async def research_run(database: Database, project_id: UUID, run_id: UUID) -> Run:
    async with database.sessions() as session:
        run = await session.scalar(
            select(Run).where(
                Run.id == run_id,
                Run.project_id == project_id,
            )
        )
        if run is None or run.effective_config.get("workflow") != "research":
            raise HTTPException(404, "Research run not found")
        return run


@router.post("", status_code=202)
async def submit(payload: RunInput, request: Request, key: Key) -> dict[str, str]:
    try:
        run = await runs.submit(
            database_for(request),
            payload.project_id,
            payload.question,
            key,
            payload.thread_id,
            payload.allow_live,
            workflow="research",
        )
    except runs.ScopedNotFound:
        raise HTTPException(404, "Project or thread not found") from None
    except runs.RunConflict as exc:
        raise HTTPException(409, str(exc)) from None
    return {"id": str(run.id), "thread_id": str(run.thread_id), "status": run.status}


@router.get("/{run_id}")
async def status(run_id: UUID, project_id: UUID, request: Request) -> dict[str, Any]:
    database = database_for(request)
    await research_run(database, project_id, run_id)
    result = await runs.read(database, project_id, run_id)
    # Internal role response cache is for recovery, not a public report contract.
    result.pop("result")
    return result


@router.get("/{run_id}/report", response_model=DecisionBrief)
async def report(run_id: UUID, project_id: UUID, request: Request) -> DecisionBrief:
    run = await research_run(database_for(request), project_id, run_id)
    if run.status != "awaiting_review" or "report" not in run.result:
        raise HTTPException(409, "Research report is not ready")
    return DecisionBrief.model_validate(run.result["report"])


@router.post("/{run_id}/resume", status_code=202)
async def resume(run_id: UUID, project_id: UUID, request: Request, key: Key) -> dict[str, str]:
    database = database_for(request)
    await research_run(database, project_id, run_id)
    try:
        run = await runs.resume(database, project_id, run_id, key)
    except runs.ScopedNotFound:
        raise HTTPException(404, "Research run not found") from None
    except runs.RunConflict as exc:
        raise HTTPException(409, str(exc)) from None
    return {"id": str(run.id), "status": run.status}
