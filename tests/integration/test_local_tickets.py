"""Approved actions through real MCP stdio and the operator API."""

import asyncio
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import func, select
from sqlalchemy.exc import DBAPIError

from decisionflow.api.app import create_app
from decisionflow.knowledge.embedding_model import FINGERPRINT
from decisionflow.mcp.client import ProjectMCP
from decisionflow.mcp.contracts import MCPToolFailure, TicketInput, TicketResult
from decisionflow.persistence.models import LocalTicket, ReportRevision, TicketOperation
from decisionflow.services import reviews, tickets
from decisionflow.services.memory import DecisionInput, MemoryInput, decide, propose, selected
from decisionflow.services.projects import create_project
from decisionflow.services.runs import read, submit
from decisionflow.worker import serve
from decisionflow.workflow.contracts import ExecutionScope

pytestmark = pytest.mark.integration


async def draft(database):
    project = await create_project(database, "Approved actions", "")
    run = await submit(database, project.id, "Synthetic decision", "draft", workflow="research")
    await serve(database.settings, asyncio.Event(), once=True)
    result = await read(database, project.id, run.id)
    assert result["status"] == "awaiting_review", result
    from decisionflow.domain.research import DecisionBrief

    report = DecisionBrief.model_validate(result["result"]["report"])
    assert report.proposed_tickets
    client = ProjectMCP(
        database.settings,
        ExecutionScope(project_id=project.id, thread_id=run.thread_id, run_id=run.id),
        FINGERPRINT,
    )
    request = TicketInput(
        project_id=project.id,
        run_id=run.id,
        revision=1,
        ticket=report.proposed_tickets[0],
        operation_key="selected-ticket",
    )
    return run, client, request


async def approve(database, run, revision=1):
    result = await reviews.submit(
        database,
        run.project_id,
        run.id,
        f"approve-{revision}",
        reviews.ReviewInput(revision=revision, decision="approve"),
    )
    await serve(database.settings, asyncio.Event(), once=True)
    assert (await read(database, run.project_id, run.id))["status"] == "approved"
    return result


async def test_real_stdio_requires_approval_and_exact_payload_then_replays(database):
    run, client, request = await draft(database)
    with pytest.raises(MCPToolFailure, match="policy_denied"):
        await client.call("create_draft_ticket", request.model_dump(mode="json"))
    review = await approve(database, run)
    changed = request.model_copy(
        update={"ticket": request.ticket.model_copy(update={"title": "Injected title"})}
    )
    with pytest.raises(MCPToolFailure, match="invalid_tool"):
        await client.call("create_draft_ticket", changed.model_dump(mode="json"))
    result = TicketResult.model_validate(
        await client.call("create_draft_ticket", request.model_dump(mode="json"))
    )
    replay = await client.call("create_draft_ticket", request.model_dump(mode="json"))
    assert TicketResult.model_validate(replay) == result
    assert result.review_id == review.id and result.ticket == request.ticket
    assert result.status == "local_draft"
    with pytest.raises(MCPToolFailure, match="policy_denied"):
        await client.call(
            "create_draft_ticket", {**request.model_dump(mode="json"), "run_id": str(uuid4())}
        )
    async with database.sessions() as session:
        assert await session.scalar(select(func.count()).select_from(LocalTicket)) == 1


async def test_concurrent_different_keys_cannot_duplicate_proposal_and_conflicting_key_denied(
    database,
):
    run, _, request = await draft(database)
    await approve(database, run)
    requests = [request.model_copy(update={"operation_key": f"concurrent-{i}"}) for i in range(3)]
    results = await asyncio.gather(*(tickets.create(database, r) for r in requests))
    assert len({r.id for r in results}) == 1
    async with database.sessions() as session:
        assert await session.scalar(select(func.count()).select_from(TicketOperation)) == 3
    # A key already used for this run may not describe a proposal in another report.
    other = await submit(database, run.project_id, "Another decision", "other", workflow="research")
    await serve(database.settings, asyncio.Event(), once=True)
    await approve(database, other)
    from decisionflow.services.runs import RunConflict

    with pytest.raises(RunConflict, match="another ticket"):
        await tickets.create(
            database,
            request.model_copy(update={"run_id": other.id, "operation_key": "concurrent-0"}),
        )


async def test_revision_approval_is_exact_and_selected_memory_can_be_promoted(database):
    run, client, original = await draft(database)
    await reviews.submit(
        database,
        run.project_id,
        run.id,
        "revise",
        reviews.ReviewInput(revision=1, decision="revise", feedback="Clarify uncertainty"),
    )
    await serve(database.settings, asyncio.Event(), once=True)
    await approve(database, run, 2)
    with pytest.raises(MCPToolFailure, match="policy_denied"):
        await client.call("create_draft_ticket", original.model_dump(mode="json"))
    async with database.sessions() as session:
        stored = await session.get(ReportRevision, (run.id, run.project_id, 2))
    from decisionflow.domain.research import DecisionBrief

    revised = DecisionBrief.model_validate(stored.report)
    result = await client.call(
        "create_draft_ticket",
        original.model_copy(
            update={"revision": 2, "ticket": revised.proposed_tickets[0]}
        ).model_dump(mode="json"),
    )
    assert TicketResult.model_validate(result).revision == 2
    candidate = await propose(
        database,
        run.project_id,
        MemoryInput(
            id=uuid4(),
            kind="decision",
            content="Selected synthetic approved decision",
            source_run_id=run.id,
        ),
    )
    async with database.sessions() as session:
        assert await selected(session, run.project_id, "synthetic") == []
    await decide(
        database,
        run.project_id,
        candidate.id,
        DecisionInput(decision="approved", actor="operator", reason="Explicitly selected"),
    )
    async with database.sessions() as session:
        memories = await selected(session, run.project_id, "synthetic")
    assert memories[0]["id"] == str(candidate.id)
    assert candidate.source_report_revision == 2


async def test_operator_api_creates_via_mcp_and_recovers_lost_response(database, monkeypatch):
    run, _, payload = await draft(database)
    await approve(database, run)
    app = create_app(database.settings.model_copy(update={"operator_api_token": SecretStr("test")}))
    headers = {"Authorization": "Bearer test", "Idempotency-Key": "http-action"}
    path = f"/api/v1/research/runs/{run.id}/tickets"
    args = {"project_id": str(run.project_id)}
    body = {"revision": 1, "proposal_id": str(payload.ticket.id)}
    call = ProjectMCP.call
    lost = False

    async def lose_response(self, name, arguments):
        nonlocal lost
        result = await call(self, name, arguments)
        if name == "create_draft_ticket" and not lost:
            lost = True
            raise MCPToolFailure("timeout")
        return result

    monkeypatch.setattr(ProjectMCP, "call", lose_response)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as http,
    ):
        assert (await http.post(path, params=args, json=body)).status_code == 401
        assert (await http.post(path, params=args, json=body, headers=headers)).status_code == 503
        response = await http.post(path, params=args, json=body, headers=headers)
        assert response.status_code == 200, response.text
        listing = await http.get(path, params=args, headers=headers)
        assert listing.json() == [response.json()]
        assert (
            await http.get(path, params={"project_id": str(uuid4())}, headers=headers)
        ).status_code == 404
        assert (
            await http.post(
                path, params=args, json={**body, "proposal_id": str(uuid4())}, headers=headers
            )
        ).status_code == 404
    async with database.sessions() as session:
        assert await session.scalar(select(func.count()).select_from(LocalTicket)) == 1


async def test_rejected_report_and_data_bearing_downgrade_are_safe(database):
    from pathlib import Path

    from alembic import command
    from alembic.config import Config

    run, client, payload = await draft(database)
    await reviews.submit(
        database,
        run.project_id,
        run.id,
        "reject",
        reviews.ReviewInput(revision=1, decision="reject"),
    )
    await serve(database.settings, asyncio.Event(), once=True)
    with pytest.raises(MCPToolFailure, match="policy_denied"):
        await client.call("create_draft_ticket", payload.model_dump(mode="json"))
    # Another approved report supplies the data-bearing migration check.
    second = await submit(database, run.project_id, "Next decision", "next", workflow="research")
    await serve(database.settings, asyncio.Event(), once=True)
    await approve(database, second)
    await tickets.create(database, payload.model_copy(update={"run_id": second.id}))
    with pytest.raises(DBAPIError, match="explicit export/removal"):
        await asyncio.to_thread(
            command.downgrade,
            Config(str(Path(__file__).resolve().parents[2] / "alembic.ini")),
            "0010_report_revisions",
        )
    assert await database.ready()
