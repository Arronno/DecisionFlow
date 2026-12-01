"""Materialize exact approved proposals as replay-safe local ticket drafts."""

from uuid import NAMESPACE_URL, uuid5

from sqlalchemy import select

from decisionflow.domain.research import DecisionBrief, DraftTicket
from decisionflow.mcp.contracts import TicketInput, TicketResult
from decisionflow.persistence.database import Database
from decisionflow.persistence.models import (
    LocalTicket,
    Project,
    ReportReview,
    ReportRevision,
    Run,
    TicketOperation,
)
from decisionflow.services.reviews import current_revision
from decisionflow.services.runs import RunConflict, ScopedNotFound, event


async def create(database: Database, request: TicketInput) -> TicketResult:
    async with database.sessions.begin() as session:
        # Serialize project operation keys, then pin approval while committing the write.
        if (
            await session.scalar(
                select(Project).where(Project.id == request.project_id).with_for_update()
            )
            is None
        ):
            raise ScopedNotFound
        run = await session.scalar(
            select(Run)
            .where(Run.id == request.run_id, Run.project_id == request.project_id)
            .with_for_update()
        )
        if run is None or run.effective_config.get("workflow") != "research":
            raise ScopedNotFound
        review = await session.scalar(
            select(ReportReview).where(
                ReportReview.run_id == run.id,
                ReportReview.project_id == request.project_id,
                ReportReview.revision == request.revision,
                ReportReview.decision == "approve",
            )
        )
        stored = await session.get(ReportRevision, (run.id, request.project_id, request.revision))
        if (
            run.status != "approved"
            or current_revision(run) != request.revision
            or review is None
            or stored is None
        ):
            raise PermissionError("The exact report revision must be approved")
        brief = DecisionBrief.model_validate(stored.report)
        proposal = next((t for t in brief.proposed_tickets if t.id == request.ticket.id), None)
        if proposal is None or proposal != request.ticket:
            raise RunConflict("Ticket payload must match an approved report proposal")
        prior = await session.scalar(
            select(TicketOperation).where(
                TicketOperation.project_id == request.project_id,
                TicketOperation.operation_key == request.operation_key,
            )
        )
        if prior is not None:
            existing = await session.get(LocalTicket, prior.ticket_id)
            if existing is None or (existing.run_id, existing.revision, existing.proposal_id) != (
                run.id,
                request.revision,
                proposal.id,
            ):
                raise RunConflict("Operation key describes another ticket")
            return result(existing)
        ticket = await session.scalar(
            select(LocalTicket).where(
                LocalTicket.run_id == run.id,
                LocalTicket.revision == request.revision,
                LocalTicket.proposal_id == proposal.id,
            )
        )
        if ticket is None:
            ticket = LocalTicket(
                id=uuid5(
                    NAMESPACE_URL,
                    f"decisionflow:ticket:{request.project_id}:{run.id}:{request.revision}:{proposal.id}",
                ),
                project_id=request.project_id,
                run_id=run.id,
                revision=request.revision,
                proposal_id=proposal.id,
                review_id=review.id,
                payload=proposal.model_dump(mode="json"),
            )
            session.add(ticket)
            await session.flush()
            event(
                run,
                session,
                "local_ticket_created",
                {"ticket_id": str(ticket.id), "revision": request.revision},
            )
        session.add(
            TicketOperation(
                project_id=request.project_id,
                operation_key=request.operation_key,
                ticket_id=ticket.id,
            )
        )
        await session.flush()
        return result(ticket)


def result(ticket: LocalTicket) -> TicketResult:
    return TicketResult(
        id=ticket.id,
        run_id=ticket.run_id,
        revision=ticket.revision,
        review_id=ticket.review_id,
        ticket=DraftTicket.model_validate(ticket.payload),
        created_at=ticket.created_at,
    )
