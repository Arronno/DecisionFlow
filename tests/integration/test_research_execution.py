"""Research API, fenced worker execution and durable graph recovery."""

import asyncio
from datetime import timedelta
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import func, select, update

from decisionflow.api.app import create_app
from decisionflow.llm.adapters import ProviderFailure
from decisionflow.llm.gate import LostClaim
from decisionflow.persistence.database import Database
from decisionflow.persistence.models import Evidence, Job, ProviderGate, Run, Source
from decisionflow.persistence.queue import Queue
from decisionflow.services.projects import create_project
from decisionflow.services.runs import RunConflict, read, resume, submit
from decisionflow.worker import process_claim, serve
from decisionflow.workflow.execution import DurableRoles, FencedSaver, execute
from decisionflow.workflow.mock import MockResearchRoles

pytestmark = pytest.mark.integration


async def claimed(database, key="research"):
    project = await create_project(database, "Research", "")
    run = await submit(
        database, project.id, "Synthetic decision question", key, workflow="research"
    )
    queue = Queue(database)
    claim = await queue.claim("research-worker")
    assert claim
    return run, claim


async def test_worker_completes_research_and_persists_real_usage_and_sources(database):
    run, claim = await claimed(database)
    assert await process_claim(Queue(database), claim, lambda c: execute(database, c))
    result = await read(database, run.project_id, run.id)
    assert result["status"] == "awaiting_review", result
    report = result["result"]["report"]
    assert report["usage"]["physical_attempts"] == 4
    assert report["usage"]["reserved_input_tokens"] == sum(
        a["reserved_input_tokens"] for a in result["usage"]
    )
    assert report["usage"]["actual_input_tokens"] is None
    assert len(result["usage"]) == 4
    async with database.sessions() as session:
        assert await session.scalar(select(func.count()).select_from(Source)) == 1
        assert await session.scalar(select(func.count()).select_from(Evidence)) == 1


async def test_research_api_idempotency_scope_report_and_diagnostic_compatibility(database):
    project = await create_project(database, "API research", "")
    app = create_app(database.settings.model_copy(update={"operator_api_token": SecretStr("test")}))
    headers = {"Authorization": "Bearer test", "Idempotency-Key": "research-api"}
    payload = {"project_id": str(project.id), "question": "Synthetic question"}
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client,
    ):
        assert (await client.post("/api/v1/research/runs", json=payload)).status_code == 401
        response = await client.post("/api/v1/research/runs", json=payload, headers=headers)
        assert response.status_code == 202
        body = response.json()
        assert (
            await client.post("/api/v1/research/runs", json=payload, headers=headers)
        ).json() == body
        assert (await client.post("/api/v1/runs", json=payload, headers=headers)).status_code == 409
        path = "/api/v1/research/runs/" + body["id"]
        params = {"project_id": str(project.id)}
        assert (
            await client.get(path + "/report", params=params, headers=headers)
        ).status_code == 409
        assert (
            await client.get(path, params={"project_id": str(uuid4())}, headers=headers)
        ).status_code == 404
        await serve(database.settings, asyncio.Event(), once=True)
        status = await client.get(path, params=params, headers=headers)
        assert status.json()["status"] == "awaiting_review", status.json()
        assert "result" not in status.json()
        report = await client.get(path + "/report", params=params, headers=headers)
        assert report.status_code == 200
        assert report.json()["usage"]["physical_attempts"] == 4
        assert (
            await client.get(path + "/report", params={"project_id": str(uuid4())}, headers=headers)
        ).status_code == 404


async def test_role_response_survives_crash_before_checkpoint_without_repeat(database, monkeypatch):
    run, claim = await claimed(database)
    delegate = MockResearchRoles()
    original = DurableRoles.invoke
    crashed = False

    async def crash(self, role, context, *, repair=False):
        nonlocal crashed
        result = await original(self, role, context, repair=repair)
        if role == "planner" and not crashed:
            crashed = True
            raise RuntimeError("Synthetic crash after response commit")
        return result

    monkeypatch.setattr(DurableRoles, "invoke", crash)
    with pytest.raises(RuntimeError):
        await execute(database, claim, roles=delegate)
    assert len(delegate.calls) == 1
    async with database.sessions.begin() as session:
        await session.execute(
            update(Job)
            .where(Job.id == claim.id)
            .values(lease_expires_at=func.clock_timestamp() - timedelta(seconds=1))
        )
    replacement = Database(database.settings)
    try:
        new_claim = await Queue(replacement).claim("restarted-worker")
        assert new_claim and new_claim.token != claim.token
        await execute(replacement, new_claim, roles=delegate)
    finally:
        await replacement.close()
    result = await read(database, run.project_id, run.id)
    assert result["status"] == "awaiting_review", result
    assert [role for role, _ in delegate.calls] == [
        "planner",
        "analysis",
        "verification",
        "synthesis",
    ]
    assert len(result["usage"]) == 4


async def test_quota_pause_resume_preserves_checkpoint_and_budget(database):
    database.settings = database.settings.model_copy(
        update={"llm_max_input_tokens_per_run": 100000}
    )
    run, claim = await claimed(database)

    class QuotaRoles(MockResearchRoles):
        async def invoke(self, role, context, *, repair=False):
            if role == "analysis":
                raise ProviderFailure("daily_quota", quota=True)
            return await super().invoke(role, context, repair=repair)

    assert await process_claim(
        Queue(database), claim, lambda c: execute(database, c, roles=QuotaRoles())
    )
    paused = await read(database, run.project_id, run.id)
    assert paused["status"] == "paused_quota"
    assert len(paused["usage"]) == 2
    async with database.sessions.begin() as session:
        current = await session.get(Run, run.id)
        assert current.active_since is None and current.remaining_seconds > 590
        await session.execute(update(ProviderGate).values(cooldown_until=None))
    await resume(database, run.project_id, run.id, "quota-resume")
    new = await Queue(database).claim("resumed-worker")
    assert new
    roles = MockResearchRoles()
    assert await process_claim(Queue(database), new, lambda c: execute(database, c, roles=roles))
    final = await read(database, run.project_id, run.id)
    assert final["status"] == "awaiting_review", (final["stop_reason"], final["usage"])
    assert all(role != "planner" for role, _ in roles.calls)
    assert len(final["usage"]) == 5
    assert final["result"]["report"]["usage"]["physical_attempts"] == 5


async def test_stale_claim_cannot_write_role_result_or_checkpoint(database):
    from decisionflow.persistence.checkpoints import checkpoint_saver

    run, claim = await claimed(database)
    async with database.sessions.begin() as session:
        await session.execute(
            update(Job)
            .where(Job.id == claim.id)
            .values(lease_expires_at=func.clock_timestamp() - timedelta(seconds=1))
        )
    replacement = await Queue(database).claim("replacement")
    assert replacement
    with pytest.raises(LostClaim):
        await DurableRoles(database, claim, MockResearchRoles()).invoke("planner", {})
    async with checkpoint_saver(database.settings) as raw:
        saver = FencedSaver(raw, database, claim)
        with pytest.raises(LostClaim):
            await saver.aput_writes({"configurable": {"thread_id": "stale"}}, [], "stale")
    assert await process_claim(Queue(database), replacement, lambda c: execute(database, c))
    assert (await read(database, run.project_id, run.id))["status"] == "awaiting_review"


async def test_budget_failure_is_terminal_and_report_unavailable(database):
    database.settings = database.settings.model_copy(update={"max_llm_calls_per_run": 3})
    run, claim = await claimed(database)
    assert await process_claim(Queue(database), claim, lambda c: execute(database, c))
    result = await read(database, run.project_id, run.id)
    assert result["status"] == "failed"
    assert "report" not in result["result"]
    assert len(result["usage"]) <= 3


async def test_schema_repair_is_counted_and_committed_without_fake_usage(database):
    database.settings = database.settings.model_copy(
        update={"llm_max_input_tokens_per_run": 100000}
    )
    run, claim = await claimed(database)

    class RepairRoles(MockResearchRoles):
        async def invoke(self, role, context, *, repair=False):
            if role == "planner" and not repair:
                return {"invalid": "contract"}
            return await super().invoke(role, context, repair=repair)

    assert await process_claim(
        Queue(database), claim, lambda c: execute(database, c, roles=RepairRoles())
    )
    result = await read(database, run.project_id, run.id)
    assert result["status"] == "awaiting_review", result["stop_reason"]
    assert len(result["usage"]) == 5
    assert all(a["outcome"] == "succeeded" for a in result["usage"])
    assert result["result"]["report"]["usage"]["physical_attempts"] == 5


async def test_changed_provider_configuration_stops_before_roles_or_tools(database):
    run, claim = await claimed(database)
    database.settings = database.settings.model_copy(update={"provider_project_label": "changed"})
    roles = MockResearchRoles()
    await execute(database, claim, roles=roles)
    result = await read(database, run.project_id, run.id)
    assert result["status"] == "failed"
    assert result["stop_reason"] == "provider_configuration_changed"
    assert roles.calls == [] and result["usage"] == []


async def test_completed_report_recovers_if_final_run_commit_was_interrupted(database, monkeypatch):
    from decisionflow.workflow.graph import ResearchWorkflow

    run, claim = await claimed(database)
    original = ResearchWorkflow.run

    async def crash(self, *, resume=False):
        await original(self, resume=resume)
        raise RuntimeError("Synthetic crash after final checkpoint")

    monkeypatch.setattr(ResearchWorkflow, "run", crash)
    roles = MockResearchRoles()
    with pytest.raises(RuntimeError):
        await execute(database, claim, roles=roles)
    monkeypatch.setattr(ResearchWorkflow, "run", original)
    recovered = MockResearchRoles()
    await execute(database, claim, roles=recovered)
    result = await read(database, run.project_id, run.id)
    assert result["status"] == "awaiting_review", result["stop_reason"]
    assert recovered.calls == [] and len(result["usage"]) == 4


async def test_expired_deadline_is_terminal_before_side_effects(database):
    run, claim = await claimed(database)
    async with database.sessions.begin() as session:
        await session.execute(update(Run).where(Run.id == run.id).values(remaining_seconds=0))
    roles = MockResearchRoles()
    await execute(database, claim, roles=roles)
    result = await read(database, run.project_id, run.id)
    assert result["status"] == "failed" and result["stop_reason"] == "deadline_exhausted"
    assert roles.calls == []


async def test_rejected_response_retains_reported_usage_and_enforces_budget(database):
    run, claim = await claimed(database)

    class RejectedRoles(MockResearchRoles):
        last_usage = {"input_tokens": 100001, "output_tokens": 3}

        async def invoke(self, role, context, *, repair=False):
            raise ProviderFailure("invalid_response")

    await execute(database, claim, roles=RejectedRoles())
    result = await read(database, run.project_id, run.id)
    assert result["status"] == "failed"
    assert result["stop_reason"] == "reported_budget_exhausted"
    assert len(result["usage"]) == 1
    assert result["usage"][0]["actual_input_tokens"] == 100001
    assert result["usage"][0]["outcome"] == "failed"


@pytest.mark.parametrize(
    ("decision", "final", "legacy"),
    [("approve", "approved", False), ("reject", "rejected", False), ("approve", "approved", True)],
)
async def test_report_review_api_and_checkpoint_recovery(
    database, monkeypatch, decision, final, legacy
):
    from decisionflow.workflow.graph import ResearchWorkflow

    run, claim = await claimed(database)

    def legacy_workflow(*args, **kwargs):
        return ResearchWorkflow(*args, **{**kwargs, "interrupt_for_review": False})

    with monkeypatch.context() as patch:
        if legacy:
            patch.setattr("decisionflow.workflow.execution.ResearchWorkflow", legacy_workflow)
        await execute(database, claim)
    before = await read(database, run.project_id, run.id)
    assert before["status"] == "awaiting_review"

    app = create_app(database.settings.model_copy(update={"operator_api_token": SecretStr("test")}))
    headers = {"Authorization": "Bearer test", "Idempotency-Key": "review-one"}
    path = f"/api/v1/research/runs/{run.id}"
    params = {"project_id": str(run.project_id)}
    payload = {"revision": 1, "decision": decision, "feedback": "Operator review"}
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client,
    ):
        report = await client.get(path + "/report", params=params, headers=headers)
        assert report.headers["Report-Revision"] == "1"
        assert (await client.post(path + "/review", params=params, json=payload)).status_code == 401
        for scope, revision, code in (
            ({"project_id": str(uuid4())}, 1, 404),
            (params, 2, 409),
        ):
            response = await client.post(
                path + "/review",
                params=scope,
                headers=headers,
                json={**payload, "revision": revision},
            )
            assert response.status_code == code
        first, replay = await asyncio.gather(
            *(
                client.post(path + "/review", params=params, headers=headers, json=payload)
                for _ in range(2)
            )
        )
        assert first.status_code == replay.status_code == 202
        assert first.json() == replay.json()
        duplicate = await client.post(
            path + "/review",
            params=params,
            headers={**headers, "Idempotency-Key": "review-two"},
            json=payload,
        )
        assert duplicate.status_code == 409
        changed = await client.post(
            path + "/review",
            params=params,
            headers=headers,
            json={**payload, "feedback": "Changed"},
        )
        assert changed.status_code == 409
        assert not await Queue(database).finish(claim)

        review_claim = await Queue(database).claim("review-worker")
        assert review_claim and review_claim.kind == "review"
        original = ResearchWorkflow.resolve_review

        async def crash_after_checkpoint(self, *args):
            snapshot = await self.graph.aget_state(self.config)
            assert snapshot.next == (() if legacy else ("review",))
            assert bool(snapshot.interrupts) != legacy
            await original(self, *args)
            raise RuntimeError("Review checkpoint saved before worker crash")

        with monkeypatch.context() as patch:
            patch.setattr(ResearchWorkflow, "resolve_review", crash_after_checkpoint)
            with pytest.raises(RuntimeError, match="worker crash"):
                await execute(database, review_claim)
        async with database.sessions.begin() as session:
            await session.execute(
                update(Job)
                .where(Job.id == review_claim.id)
                .values(lease_expires_at=func.clock_timestamp() - timedelta(seconds=1))
            )
        await serve(database.settings, asyncio.Event(), once=True)
        after = await read(database, run.project_id, run.id)
        assert after["status"] == final
        assert after["usage"] == before["usage"]
        assert sum(item["type"] == final for item in after["events"]) == 1
        assert (await client.get(path + "/report", params=params, headers=headers)).json() == (
            report.json()
        )
        history = await client.get(path + "/reviews", params=params, headers=headers)
        assert history.json() == [first.json()]
        replay_after = await client.post(
            path + "/review", params=params, headers=headers, json=payload
        )
        assert replay_after.json() == first.json()


async def test_revision_reuses_verified_context_and_publishes_once(database, monkeypatch):
    from decisionflow.persistence.models import ConversationTurn
    from decisionflow.services import memory
    from decisionflow.workflow.graph import ResearchWorkflow

    run, claim = await claimed(database)
    queue = Queue(database)
    assert await process_claim(queue, claim, lambda c: execute(database, c))
    initial = await read(database, run.project_id, run.id)
    candidate = await memory.propose(
        database,
        run.project_id,
        memory.MemoryInput(
            id=uuid4(), kind="research_summary", content="Draft one only", source_run_id=run.id
        ),
    )
    app = create_app(database.settings.model_copy(update={"operator_api_token": SecretStr("test")}))
    headers = {"Authorization": "Bearer test", "Idempotency-Key": "revise-first"}
    path = f"/api/v1/research/runs/{run.id}"
    params = {"project_id": str(run.project_id)}
    payload = {"revision": 1, "decision": "revise", "feedback": "Clarify the summary"}
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client,
    ):
        response = await client.post(
            path + "/review", params=params, headers=headers, json={**payload, "feedback": " "}
        )
        assert response.status_code == 422
        accepted = await client.post(path + "/review", params=params, headers=headers, json=payload)
        assert accepted.status_code == 202
        revised_claim = await queue.claim("revision-worker")
        assert revised_claim and revised_claim.kind == "review"
        original = ResearchWorkflow.resume_revision

        async def crash(self, *args):
            result = await original(self, *args)
            assert result["status"] == "awaiting_review", result.get("stop_reason")
            raise RuntimeError("Worker crashed after revision checkpoint")

        roles = MockResearchRoles()
        with monkeypatch.context() as patch:
            patch.setattr(ResearchWorkflow, "resume_revision", crash)
            with pytest.raises(RuntimeError, match="after revision checkpoint"):
                await execute(database, revised_claim, roles=roles)
        assert roles.calls == [("synthesis", False)]
        pending = await client.get(path + "/report", params=params, headers=headers)
        assert pending.headers["Report-Revision"] == "1"
        assert pending.json() == initial["result"]["report"]
        async with database.sessions.begin() as session:
            await session.execute(
                update(Job)
                .where(Job.id == revised_claim.id)
                .values(lease_expires_at=func.clock_timestamp() - timedelta(seconds=1))
            )
        await serve(database.settings, asyncio.Event(), once=True)
        after = await client.get(path, params=params, headers=headers)
        assert after.json()["status"] == "awaiting_review", after.json()
        assert after.json()["report_revision"] == 2
        latest = await client.get(path + "/report", params=params, headers=headers)
        assert latest.headers["Report-Revision"] == "2"
        report = latest.json()
        assert report["usage"]["physical_attempts"] == 5
        assert report["executive_summary"] != pending.json()["executive_summary"]
        for field in ("analysis", "verification", "references", "evidence", "as_of", "coverage"):
            assert report[field] == pending.json()[field]
        old = await client.get(path + "/report", params={**params, "revision": 1}, headers=headers)
        assert old.json() == pending.json()
        replay = await client.post(path + "/review", params=params, headers=headers, json=payload)
        assert replay.json() == accepted.json()
        new_key = {**headers, "Idempotency-Key": "approve-second"}
        for revision, code in [(1, 409), (2, 202)]:
            response = await client.post(
                path + "/review",
                params=params,
                headers=new_key,
                json={"revision": revision, "decision": "approve"},
            )
            assert response.status_code == code
        await serve(database.settings, asyncio.Event(), once=True)
        final = await read(database, run.project_id, run.id)
        assert final["status"] == "approved"
        assert len(final["usage"]) == 5
        history = await client.get(path + "/reviews", params=params, headers=headers)
        assert [(row["revision"], row["decision"]) for row in history.json()] == [
            (1, "revise"),
            (2, "approve"),
        ]
        with pytest.raises(RunConflict, match="earlier report revision"):
            await memory.decide(
                database,
                run.project_id,
                candidate.id,
                memory.DecisionInput(decision="approved", actor="operator", reason="Reviewed"),
            )
        follow_up = await submit(
            database,
            run.project_id,
            "Follow-up",
            "after-revision",
            run.thread_id,
            workflow="research",
        )
        turn = follow_up.effective_config["context_snapshot"]["recent_turns"][0]
        assert turn["assistant"] == report["executive_summary"]
        assert turn["review_status"] == "approved"
        async with database.sessions() as session:
            assert await session.scalar(select(func.count()).select_from(ConversationTurn)) == 1


@pytest.mark.parametrize("quota_pause", [False, True])
async def test_revision_preserves_call_budget_and_resumes_from_quota(database, quota_pause):
    from decisionflow.services import reviews

    database.settings = database.settings.model_copy(
        update={
            "max_llm_calls_per_run": 12 if quota_pause else 4,
            "llm_max_input_tokens_per_run": 100000,
        }
    )
    run, claim = await claimed(database)
    queue = Queue(database)
    assert await process_claim(queue, claim, lambda c: execute(database, c))
    await reviews.submit(
        database,
        run.project_id,
        run.id,
        "revise",
        reviews.ReviewInput(revision=1, decision="revise", feedback="Improve summary"),
    )
    revision = await queue.claim("revision-worker")
    assert revision

    class QuotaRoles(MockResearchRoles):
        async def invoke(self, role, context, *, repair=False):
            assert role == "synthesis"
            assert context["revision_feedback"] == "Improve summary"
            assert context["previous_draft"]["executive_summary"]
            raise ProviderFailure("daily_quota", quota=True)

    assert await process_claim(queue, revision, lambda c: execute(database, c, roles=QuotaRoles()))
    current = await read(database, run.project_id, run.id)
    assert current["result"]["report_revision"] == 1
    if not quota_pause:
        assert current["status"] == "failed"
        assert current["stop_reason"] == "role_budget_exhausted"
        assert len(current["usage"]) == 4
        return
    assert current["status"] == "paused_quota"
    async with database.sessions.begin() as session:
        await session.execute(update(ProviderGate).values(cooldown_until=None))
    await resume(database, run.project_id, run.id, "resume-revision")
    retry = await queue.claim("quota-retry")
    assert retry and retry.kind == "run"
    roles = MockResearchRoles()
    assert await process_claim(queue, retry, lambda c: execute(database, c, roles=roles))
    final = await read(database, run.project_id, run.id)
    assert final["status"] == "awaiting_review", final["stop_reason"]
    assert final["result"]["report_revision"] == 2
    assert roles.calls == [("synthesis", False)]
    assert len(final["usage"]) == 6


async def test_report_revision_migration_preserves_existing_reviews(database):
    from pathlib import Path

    from alembic import command
    from alembic.config import Config

    from decisionflow.persistence.models import ReportReview, ReportRevision
    from decisionflow.services import reviews

    run, claim = await claimed(database)
    queue = Queue(database)
    assert await process_claim(queue, claim, lambda c: execute(database, c))
    await reviews.submit(
        database,
        run.project_id,
        run.id,
        "approve-before-upgrade",
        reviews.ReviewInput(revision=1, decision="approve"),
    )
    await serve(database.settings, asyncio.Event(), once=True)
    configuration = Config(str(Path(__file__).resolve().parents[2] / "alembic.ini"))
    await asyncio.to_thread(command.downgrade, configuration, "0009_report_reviews")
    await asyncio.to_thread(command.upgrade, configuration, "head")
    async with database.sessions() as session:
        report = await session.get(ReportRevision, (run.id, run.project_id, 1))
        assert report is not None
        review = await session.scalar(select(ReportReview).where(ReportReview.run_id == run.id))
        assert review is not None
        assert (review.revision, review.decision) == (1, "approve")
    result = await read(database, run.project_id, run.id)
    assert result["status"] == "approved"
    assert report.report == result["result"]["report"]
