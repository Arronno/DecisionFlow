"""Operator-authenticated, project-scoped research submission and report reads."""

from typing import Any
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import Field
from sqlalchemy import select

from decisionflow.api.projects import database_for
from decisionflow.api.runs import Key, RunInput
from decisionflow.domain.research import Contract, DecisionBrief
from decisionflow.knowledge.embedding_model import FINGERPRINT
from decisionflow.mcp.client import ProjectMCP
from decisionflow.mcp.contracts import MCPToolFailure, TicketInput, TicketResult
from decisionflow.persistence.database import Database
from decisionflow.persistence.models import LocalTicket, ReportReview, ReportRevision, Run
from decisionflow.services import reviews, runs, tickets
from decisionflow.workflow.contracts import ExecutionScope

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


class TicketSelection(Contract):
    revision: int = Field(ge=1, strict=True)
    proposal_id: UUID


@router.post("/{run_id}/tickets", response_model=TicketResult)
async def create_ticket(
    run_id: UUID, project_id: UUID, payload: TicketSelection, request: Request, key: Key
) -> TicketResult:
    database = database_for(request)
    run = await research_run(database, project_id, run_id)
    async with database.sessions() as session:
        stored = await session.get(ReportRevision, (run_id, project_id, payload.revision))
    if stored is None:
        raise HTTPException(404, "Report revision not found")
    brief = DecisionBrief.model_validate(stored.report)
    proposal = next(
        (ticket for ticket in brief.proposed_tickets if ticket.id == payload.proposal_id), None
    )
    if proposal is None:
        raise HTTPException(404, "Proposed ticket not found")
    client = ProjectMCP(
        database.settings,
        ExecutionScope(project_id=project_id, thread_id=run.thread_id, run_id=run_id),
        FINGERPRINT,
    )
    try:
        result = await client.call(
            "create_draft_ticket",
            TicketInput(
                project_id=project_id,
                run_id=run_id,
                revision=payload.revision,
                ticket=proposal,
                operation_key=key,
            ).model_dump(mode="json"),
        )
    except MCPToolFailure as exc:
        if exc.category in ("policy_denied", "invalid_tool"):
            raise HTTPException(
                409, "Ticket requires current approval and a matching operation key"
            ) from None
        raise HTTPException(
            503, "Local ticket service unavailable; retry with the same key"
        ) from None
    return TicketResult.model_validate(result)


@router.get("/{run_id}/tickets", response_model=list[TicketResult])
async def local_tickets(run_id: UUID, project_id: UUID, request: Request) -> list[TicketResult]:
    database = database_for(request)
    await research_run(database, project_id, run_id)
    async with database.sessions() as session:
        rows = (
            await session.scalars(
                select(LocalTicket)
                .where(LocalTicket.project_id == project_id, LocalTicket.run_id == run_id)
                .order_by(LocalTicket.created_at, LocalTicket.id)
                .limit(100)
            )
        ).all()
    return [tickets.result(item) for item in rows]


@router.get("")
async def list_research_runs(
    project_id: UUID, request: Request, offset: int = 0, limit: int = 50
) -> list[dict[str, Any]]:
    from decisionflow.persistence.models import Project

    if offset < 0 or not 1 <= limit <= 100:
        raise HTTPException(422, "Invalid run page")
    async with database_for(request).sessions() as session:
        if await session.get(Project, project_id) is None:
            raise HTTPException(404, "Project not found")
        rows = (
            await session.scalars(
                select(Run)
                .where(
                    Run.project_id == project_id,
                    Run.effective_config["workflow"].astext == "research",
                )
                .order_by(Run.created_at.desc(), Run.id)
                .offset(offset)
                .limit(limit)
            )
        ).all()
    return [
        {
            "id": str(row.id),
            "question": row.question,
            "status": row.status,
            "thread_id": str(row.thread_id),
            "created_at": row.created_at,
            "revision": reviews.current_revision(row),
        }
        for row in rows
    ]
