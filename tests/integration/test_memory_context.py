"""Approval, immutable history, frozen continuity and bounded research execution."""

import asyncio
import json
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr, ValidationError
from sqlalchemy import func, select, update
from sqlalchemy.exc import DBAPIError

from decisionflow.api.app import create_app
from decisionflow.persistence.models import ConversationSummary, ConversationTurn, Memory, Run
from decisionflow.persistence.queue import Queue
from decisionflow.services.conversation import record
from decisionflow.services.memory import DecisionInput, MemoryInput, decide, propose, selected
from decisionflow.services.projects import create_project
from decisionflow.services.runs import RunConflict, ScopedNotFound, read, submit
from decisionflow.worker import process_claim
from decisionflow.workflow.execution import execute
from decisionflow.workflow.mock import MockResearchRoles

pytestmark = pytest.mark.integration


def preference(content="Prefer local PostgreSQL", **kwargs):
    return MemoryInput(id=uuid4(), kind="preference", content=content, **kwargs)


def approval(decision="approved"):
    return DecisionInput(decision=decision, actor="local-operator", reason="Explicitly reviewed")


async def active(database, project, question="PostgreSQL"):
    async with database.sessions() as session:
        return await selected(session, project, question)


async def test_memory_approval_replay_supersession_and_scope(database):
    project = await create_project(database, "Memory", "")
    other = await create_project(database, "Other", "")
    original = preference()
    item = await propose(database, project.id, original)
    assert (await propose(database, project.id, original)).id == item.id
    assert await active(database, project.id) == []
    first = await decide(database, project.id, item.id, approval())
    assert (await decide(database, project.id, item.id, approval())).id == first.id
    with pytest.raises(RunConflict):
        await decide(database, project.id, item.id, approval("rejected"))
    with pytest.raises(ScopedNotFound):
        await decide(database, other.id, item.id, approval())
    assert await active(database, other.id) == []
    candidate = await propose(
        database, project.id, preference("Prefer SQLite", supersedes_id=item.id)
    )
    assert (await active(database, project.id))[0]["id"] == str(item.id)
    await decide(database, project.id, candidate.id, approval())
    current = await active(database, project.id)
    assert [m["id"] for m in current] == [str(candidate.id)]
    assert current[0]["freshly_verified"] is False
    stale = await propose(
        database, project.id, preference("Another preference", supersedes_id=item.id)
    )
    with pytest.raises(RunConflict, match="still be active"):
        await decide(database, project.id, stale.id, approval())
    async with database.sessions.begin() as session:
        with pytest.raises(DBAPIError):
            await session.execute(
                update(Memory).where(Memory.id == item.id).values(content="overwrite")
            )


async def test_concurrent_supersession_has_one_winner(database):
    project = await create_project(database, "Concurrency", "")
    original = await propose(database, project.id, preference())
    await decide(database, project.id, original.id, approval())
    candidates = [
        await propose(database, project.id, preference(str(i), supersedes_id=original.id))
        for i in range(2)
    ]
    results = await asyncio.gather(
        *(decide(database, project.id, c.id, approval()) for c in candidates),
        return_exceptions=True,
    )
    assert sum(isinstance(r, RunConflict) for r in results) == 1
    assert len(await active(database, project.id)) == 1


async def test_unreviewed_report_cannot_promote_and_preference_cannot_use_scraped_origin(database):
    project = await create_project(database, "Provenance", "")
    run = await submit(database, project.id, "Question", "report-memory", workflow="research")
    claim = await Queue(database).claim("memory-worker")
    assert claim
    await process_claim(Queue(database), claim, lambda c: execute(database, c))
    item = await propose(
        database,
        project.id,
        MemoryInput(
            id=uuid4(), kind="research_summary", content="Old finding", source_run_id=run.id
        ),
    )
    with pytest.raises(RunConflict, match="Unreviewed"):
        await decide(database, project.id, item.id, approval())
    with pytest.raises(ValidationError):
        preference(source_run_id=run.id)
    async with database.sessions.begin() as session:
        await session.execute(update(Run).where(Run.id == run.id).values(status="rejected"))
    with pytest.raises(RunConflict):
        await decide(database, project.id, item.id, approval())
    # Simulate the future Phase 4 report approval boundary, not an HTTP review endpoint.
    async with database.sessions.begin() as session:
        await session.execute(update(Run).where(Run.id == run.id).values(status="approved"))
    await decide(database, project.id, item.id, approval())
    assert await active(database, project.id, "unrelated") == []
    assert (await active(database, project.id, "finding"))[0]["source_run_id"] == str(run.id)


async def test_frozen_memory_is_used_by_roles_and_report_turn_is_atomic(database):
    project = await create_project(database, "Context", "")
    item = await propose(database, project.id, preference())
    await decide(database, project.id, item.id, approval())
    run = await submit(database, project.id, "Question", "frozen", workflow="research")
    replacement = await propose(
        database, project.id, preference("Prefer SQLite", supersedes_id=item.id)
    )
    await decide(database, project.id, replacement.id, approval())

    class RecordingRoles(MockResearchRoles):
        async def invoke(self, role, context, *, repair=False):
            assert context["continuity"]["memories"][0]["id"] == str(item.id)
            return await super().invoke(role, context, repair=repair)

    claim = await Queue(database).claim("context-worker")
    assert claim
    await process_claim(
        Queue(database), claim, lambda c: execute(database, c, roles=RecordingRoles())
    )
    result = await read(database, project.id, run.id)
    assert result["status"] == "awaiting_review", result["stop_reason"]
    async with database.sessions.begin() as session:
        stored = await session.get(Run, run.id)
        await record(session, stored, "replay must not change original")
        turns = (await session.scalars(select(ConversationTurn))).all()
        assert len(turns) == 1
        assert turns[0].assistant_text == result["result"]["report"]["executive_summary"]
    # A second run can follow an explicitly resolved first run on the same thread.
    async with database.sessions.begin() as session:
        await session.execute(update(Run).where(Run.id == run.id).values(status="rejected"))
    following = await submit(
        database, project.id, "Follow-up", "follow", run.thread_id, workflow="research"
    )
    assert following.effective_config["context_snapshot"]["recent_turns"][0]["run_id"] == str(
        run.id
    )
    assert following.effective_config["context_snapshot"]["memories"][0]["id"] == str(
        replacement.id
    )


async def test_summary_versions_preserve_raw_turns_and_recent_four(database):
    project = await create_project(database, "Summaries", "")
    thread_id = None
    for i in range(7):
        run = await submit(
            database,
            project.id,
            f"Constraint {i}: keep evidence IDs",
            f"turn-{i}",
            thread_id,
            workflow="research",
        )
        thread_id = run.thread_id
        async with database.sessions.begin() as session:
            stored = await session.get(Run, run.id)
            stored.status = "rejected"
            await record(session, stored, f"Draft with uncertainty {i}")
    next_run = await submit(database, project.id, "Next", "next", thread_id, workflow="research")
    context = next_run.effective_config["context_snapshot"]
    assert [t["sequence"] for t in context["recent_turns"]] == [4, 5, 6, 7]
    assert context["summary"]["version"] == 2
    assert context["summary"]["through_sequence"] == 3
    async with database.sessions() as session:
        summaries = (
            await session.scalars(select(ConversationSummary).order_by(ConversationSummary.version))
        ).all()
        assert [s.through_sequence for s in summaries] == [2, 3]
        assert all(len(s.content.encode()) <= 2000 for s in summaries)
        assert (
            json.loads(summaries[0].content)["turns"][0]["user"]
            == "Constraint 0: keep evidence IDs"
        )
        assert await session.scalar(select(func.count()).select_from(ConversationTurn)) == 7


async def test_context_overflow_stops_before_provider_dispatch(database):
    database.settings = database.settings.model_copy(update={"context_input_target": 1000})
    project = await create_project(database, "Tiny budget", "")
    run = await submit(database, project.id, "Question", "overflow", workflow="research")
    claim = await Queue(database).claim("overflow-worker")
    assert claim
    roles = MockResearchRoles()
    await process_claim(Queue(database), claim, lambda c: execute(database, c, roles=roles))
    result = await read(database, project.id, run.id)
    assert result["status"] == "failed"
    assert result["stop_reason"] == "context_budget_exhausted"
    assert result["usage"] == []


async def test_memory_http_auth_scope_and_history(database):
    project = await create_project(database, "HTTP memory", "")
    app = create_app(database.settings.model_copy(update={"operator_api_token": SecretStr("test")}))
    headers = {"Authorization": "Bearer test"}
    path = f"/api/v1/projects/{project.id}/memories"
    payload = preference().model_dump(mode="json")
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client,
    ):
        assert (await client.post(path, json=payload)).status_code == 401
        response = await client.post(path, json=payload, headers=headers)
        assert response.status_code == 201
        assert response.json()["decision"] == "pending"
        assert (
            await client.post(
                path + f"/{payload['id']}/decision", json=approval().model_dump(), headers=headers
            )
        ).status_code == 200
        listing = (await client.get(path, headers=headers)).json()
        assert listing["items"][0]["active"] is True
        assert (
            await client.get(f"/api/v1/projects/{uuid4()}/memories", headers=headers)
        ).status_code == 404
        assert (await client.get(path, params={"limit": 101}, headers=headers)).status_code == 422
        assert (
            await client.get(
                f"/api/v1/projects/{project.id}/threads/{uuid4()}/context", headers=headers
            )
        ).status_code == 404


async def test_long_turn_summary_omits_whole_entries_without_losing_raw_history(database):
    project = await create_project(database, "Long history", "")
    thread_id = None
    for i in range(6):
        run = await submit(
            database, project.id, "界" * 1000, f"long-{i}", thread_id, workflow="research"
        )
        thread_id = run.thread_id
        async with database.sessions.begin() as session:
            stored = await session.get(Run, run.id)
            stored.status = "rejected"
            await record(session, stored, "uncertain draft")
    async with database.sessions() as session:
        summary = await session.scalar(select(ConversationSummary))
        payload = json.loads(summary.content)
        assert payload["omitted_turns"] == 2
        assert payload["turns"] == []
        assert len(summary.content.encode()) <= 2000
        assert await session.scalar(select(func.count()).select_from(ConversationTurn)) == 6


async def test_conversation_scope_and_memory_downgrade_guard(database):
    from pathlib import Path

    from alembic import command
    from alembic.config import Config

    project = await create_project(database, "Scope", "")
    run = await submit(database, project.id, "Question", "scope", workflow="research")
    second = await submit(database, project.id, "Other thread", "scope-other", workflow="research")
    with pytest.raises(DBAPIError):
        async with database.sessions.begin() as session:
            session.add(
                ConversationTurn(
                    project_id=project.id,
                    thread_id=second.thread_id,
                    run_id=run.id,
                    sequence=1,
                    user_text="q",
                    assistant_text="a",
                )
            )
    await propose(database, project.id, preference())
    configuration = Config(str(Path(__file__).resolve().parents[2] / "alembic.ini"))
    with pytest.raises(DBAPIError, match="explicit export/removal"):
        await asyncio.to_thread(command.downgrade, configuration, "0007_knowledge_retrieval")
    assert await database.ready()
