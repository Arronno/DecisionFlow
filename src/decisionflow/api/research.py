"""Operator-authenticated, project-scoped research submission and report reads."""

from typing import Any
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, Response
from sqlalchemy import select

from decisionflow.api.projects import database_for
from decisionflow.api.runs import Key, RunInput
from decisionflow.domain.research import DecisionBrief
from decisionflow.persistence.database import Database
from decisionflow.persistence.models import ReportReview, ReportRevision, Run
from decisionflow.services import reviews, runs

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
    internal = result.pop("result")
    if "report" in internal:
        result["report_revision"] = internal.get("report_revision", reviews.REPORT_REVISION)
    return result


@router.get("/{run_id}/report", response_model=DecisionBrief)
async def report(
    run_id: UUID,
    project_id: UUID,
    request: Request,
    response: Response,
    revision: int | None = None,
) -> DecisionBrief:
    database = database_for(request)
    await research_run(database, project_id, run_id)
    query = select(ReportRevision).where(
        ReportRevision.run_id == run_id, ReportRevision.project_id == project_id
    )
    if revision is not None:
        query = query.where(ReportRevision.revision == revision)
    async with database.sessions() as session:
        stored = await session.scalar(query.order_by(ReportRevision.revision.desc()).limit(1))
    if stored is None:
        if revision is not None:
            raise HTTPException(404, "Research report revision not found")
        raise HTTPException(409, "Research report is not ready")
    response.headers["Report-Revision"] = str(stored.revision)
    return DecisionBrief.model_validate(stored.report)


def review_data(review: ReportReview) -> dict[str, Any]:
    return {
        "id": str(review.id),
        "revision": review.revision,
        "decision": review.decision,
        "feedback": review.feedback,
        "created_at": review.created_at,
    }


@router.post("/{run_id}/review", status_code=202)
async def review(
    run_id: UUID, project_id: UUID, payload: reviews.ReviewInput, request: Request, key: Key
) -> dict[str, Any]:
    try:
        result = await reviews.submit(database_for(request), project_id, run_id, key, payload)
    except runs.ScopedNotFound:
        raise HTTPException(404, "Research run not found") from None
    except runs.RunConflict as exc:
        raise HTTPException(409, str(exc)) from None
    return review_data(result)


@router.get("/{run_id}/reviews")
async def review_history(run_id: UUID, project_id: UUID, request: Request) -> list[dict[str, Any]]:
    database = database_for(request)
    await research_run(database, project_id, run_id)
    async with database.sessions() as session:
        result = await session.scalars(
            select(ReportReview)
            .where(ReportReview.run_id == run_id, ReportReview.project_id == project_id)
            .order_by(ReportReview.revision)
        )
        return [review_data(item) for item in result]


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
