"""Durable model reservations, run API, quota pauses, and recovery."""

import asyncio
from dataclasses import replace
from datetime import timedelta
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import func, select, update

from decisionflow.api.app import create_app
from decisionflow.llm.adapters import MockAdapter, ProviderFailure, Result, estimated_input
from decisionflow.llm.diagnostic import execute
from decisionflow.llm.gate import Gate, LostClaim
from decisionflow.persistence.database import Database
from decisionflow.persistence.models import Job, ProviderGate, Run
from decisionflow.persistence.queue import Queue
from decisionflow.services.projects import create_project
from decisionflow.services.runs import RunConflict, read, resume, submit
from decisionflow.worker import process_claim

pytestmark = pytest.mark.integration


async def claimed(database: Database, key: str = "model", allow_live: bool = False):
    project = await create_project(database, "Diagnostic project", "")
    run = await submit(database, project.id, "A synthetic question", key, allow_live=allow_live)
    async with database.sessions() as session:
        job_id = await session.scalar(select(Job.id).where(Job.run_id == run.id))
    claim = await Queue(database).claim("model-worker", job_id=job_id)
    assert claim
    return run, claim


async def test_mock_run_worker_persists_result_attempts_and_events(database: Database) -> None:
    run, claim = await claimed(database)
    assert await process_claim(Queue(database), claim, lambda c: execute(database, c))
    result = await read(database, run.project_id, run.id)
    assert result["status"] == "succeeded"
    assert result["result"]["tool_call"]["value"] == "ok"
    assert len(result["usage"]) == 2
    assert all(
        a["outcome"] == "succeeded" and a["actual_input_tokens"] is None for a in result["usage"]
    )
    assert [e["sequence"] for e in result["events"]] == list(range(1, len(result["events"]) + 1))
    assert result["events"][-1]["type"] == "succeeded"


async def test_api_idempotency_scope_and_active_thread_conflict(database: Database) -> None:
    app = create_app(
        database.settings.model_copy(update={"operator_api_token": SecretStr("test-token")})
    )
    project = await create_project(database, "Project", "")
    payload = {"project_id": str(project.id), "question": "Diagnostic"}
    headers = {"Authorization": "Bearer test-token", "Idempotency-Key": "first"}
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client,
    ):
        first = await client.post("/api/v1/runs", json=payload, headers=headers)
        assert first.status_code == 202
        assert (
            await client.post("/api/v1/runs", json=payload, headers=headers)
        ).json() == first.json()
        assert (
            await client.post(
                "/api/v1/runs", json={**payload, "question": "Different"}, headers=headers
            )
        ).status_code == 409
        duplicate = {**payload, "thread_id": first.json()["thread_id"]}
        assert (
            await client.post(
                "/api/v1/runs", json=duplicate, headers={**headers, "Idempotency-Key": "second"}
            )
        ).status_code == 409
        path = f"/api/v1/runs/{first.json()['id']}"
        assert (
            await client.get(path, params={"project_id": str(uuid4())}, headers=headers)
        ).status_code == 404
        assert (
            await client.get(path, params={"project_id": str(project.id)}, headers=headers)
        ).status_code == 200
        assert (
            await client.post(
                "/api/v1/runs", json=payload, headers={"Authorization": "Bearer test-token"}
            )
        ).status_code == 422


@pytest.mark.parametrize(
    "field,value,reason",
    [
        ("max_llm_calls_per_run", 1, "call_budget_exhausted"),
        ("llm_max_input_tokens_per_run", 1000, "input_budget_exhausted"),
        ("llm_max_output_tokens_per_run", 128, "output_budget_exhausted"),
    ],
)
async def test_budgets_stop_before_dispatch(
    database: Database, field: str, value: int, reason: str
) -> None:
    database.settings = database.settings.model_copy(update={field: value})
    run, claim = await claimed(database)
    await execute(database, claim, adapter=MockAdapter())
    result = await read(database, run.project_id, run.id)
    assert result["status"] == "failed" and result["stop_reason"] == reason
    assert len(result["usage"]) == (1 if field == "max_llm_calls_per_run" else 0)


async def test_deadline_survives_worker_restart(database: Database) -> None:
    run, claim = await claimed(database)
    async with database.sessions.begin() as session:
        await session.execute(update(Run).where(Run.id == run.id).values(remaining_seconds=0))
    await execute(database, claim, adapter=MockAdapter())
    result = await read(database, run.project_id, run.id)
    assert result["stop_reason"] == "deadline_exhausted" and result["usage"] == []


async def test_concurrent_gate_reservations_allow_only_one_provider_request(
    database: Database,
) -> None:
    one, first = await claimed(database, "first")
    two, second = await claimed(database, "second")
    gate = Gate(database)
    reservations = await asyncio.gather(
        gate.reserve(first, "structured", 2000), gate.reserve(second, "structured", 2000)
    )
    assert sum(r is not None for r in reservations) == 1
    statuses = [(await read(database, r.project_id, r.id))["status"] for r in (one, two)]
    assert sorted(statuses) == ["paused_quota", "running"]


async def test_stale_lease_cannot_settle_provider_response(database: Database) -> None:
    run, claim = await claimed(database)
    reservation = await Gate(database).reserve(claim, "structured", 2000)
    assert reservation
    with pytest.raises(LostClaim):
        await Gate(database).settle(
            replace(claim, token=uuid4()), reservation, Result({"summary": "bad"}), None, 1
        )
    async with database.sessions.begin() as session:
        await session.execute(
            update(Job)
            .where(Job.id == claim.id)
            .values(lease_expires_at=func.now() - timedelta(seconds=1))
        )
    with pytest.raises(LostClaim):
        await Gate(database).settle(claim, reservation, Result({"summary": "bad"}), None, 1)
    assert (await read(database, run.project_id, run.id))["result"] == {}


async def test_crash_reservation_remains_counted_and_ambiguous(database: Database) -> None:
    database.settings = database.settings.model_copy(update={"max_llm_calls_per_run": 1})
    run, claim = await claimed(database)
    assert await Gate(database).reserve(claim, "structured", 2000)
    async with database.sessions.begin() as session:
        await session.execute(
            update(Job)
            .where(Job.id == claim.id)
            .values(lease_expires_at=func.now() - timedelta(seconds=1))
        )
    new_claim = await Queue(database).claim("replacement")
    assert new_claim
    await execute(database, new_claim, adapter=MockAdapter())
    result = await read(database, run.project_id, run.id)
    assert result["stop_reason"] == "call_budget_exhausted"
    assert len(result["usage"]) == 1 and result["usage"][0]["outcome"] == "ambiguous"


async def test_daily_quota_pause_resume_keeps_original_budget(database: Database) -> None:
    run, claim = await claimed(database)

    class Quota(MockAdapter):
        async def invoke(self, node, question):
            raise ProviderFailure("daily_quota", quota=True, retry_after=30)

    await execute(database, claim, adapter=Quota())
    status = await read(database, run.project_id, run.id)
    assert status["status"] == "paused_quota" and len(status["usage"]) == 1
    assert await Queue(database).finish(claim)
    with pytest.raises(RunConflict):
        await resume(database, run.project_id, run.id, "resume")
    async with database.sessions.begin() as session:
        await session.execute(update(Run).where(Run.id == run.id).values(next_retry_at=func.now()))
        await session.execute(update(ProviderGate).values(cooldown_until=None))
    restored = await resume(database, run.project_id, run.id, "resume")
    assert restored.resume_count == 1
    assert (await resume(database, run.project_id, run.id, "resume")).resume_count == 1
    new = await Queue(database).claim("resumed")
    assert new
    await execute(database, new, adapter=MockAdapter())
    result = await read(database, run.project_id, run.id)
    assert result["status"] == "succeeded" and len(result["usage"]) == 3


async def test_transient_retries_are_persisted_and_bounded(database: Database) -> None:
    run, claim = await claimed(database)

    class Transient(MockAdapter):
        async def invoke(self, node, question):
            raise ProviderFailure("provider_unavailable", retryable=True)

    async def fast_wait(delay):
        async with database.sessions.begin() as session:
            await session.execute(update(Run).where(Run.id == run.id).values(next_retry_at=None))
            await session.execute(update(ProviderGate).values(cooldown_until=None))

    await execute(database, claim, adapter=Transient(), sleep=fast_wait, jitter=lambda: 0)
    result = await read(database, run.project_id, run.id)
    assert result["status"] == "failed" and len(result["usage"]) == 3
    assert [a["attempt"] for a in result["usage"]] == [1, 2, 3]


async def test_cancelled_call_retains_reservation_and_cooldown(database: Database) -> None:
    run, claim = await claimed(database)
    entered = asyncio.Event()

    class Block(MockAdapter):
        async def invoke(self, node, question):
            entered.set()
            await asyncio.Event().wait()

    task = asyncio.create_task(execute(database, claim, adapter=Block()))
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    result = await read(database, run.project_id, run.id)
    assert len(result["usage"]) == 1 and result["usage"][0]["outcome"] == "reserved"
    async with database.sessions() as session:
        assert await session.scalar(select(ProviderGate.active_until)) is not None


async def test_rolling_rate_limit_uses_persisted_attempts(database: Database) -> None:
    database.settings = database.settings.model_copy(
        update={
            "llm_mode": "gemini",
            "gemini_api_key": SecretStr("synthetic"),
            "gemini_requests_per_minute": 1,
        }
    )
    run, claim = await claimed(database, allow_live=True)
    await execute(database, claim, adapter=MockAdapter())  # Explicit fake: no Gemini network.
    result = await read(database, run.project_id, run.id)
    assert result["status"] == "paused_quota" and result["stop_reason"] == "local_rate_limit"
    assert len(result["usage"]) == 1


async def test_reported_usage_kept_separate_from_reservations(database: Database) -> None:
    run, claim = await claimed(database)

    class Usage(MockAdapter):
        async def invoke(self, node, question):
            result = await super().invoke(node, question)
            return Result(
                result.data,
                {"input_tokens": 10, "output_tokens": 20, "output_token_details": {"reasoning": 5}},
            )

    await execute(database, claim, adapter=Usage())
    result = await read(database, run.project_id, run.id)
    for attempt in result["usage"]:
        assert attempt["actual_input_tokens"] == 10
        assert attempt["reserved_input_tokens"] == estimated_input(run.question)
        assert attempt["usage_details"]["output_token_details"]["reasoning"] == 5


async def test_request_timeout_is_persisted_as_ambiguous(database: Database) -> None:
    database.settings = database.settings.model_copy(update={"llm_request_timeout_seconds": 0.01})
    run, claim = await claimed(database)

    class Timeout(MockAdapter):
        async def invoke(self, node, question):
            await asyncio.Event().wait()

    await execute(database, claim, adapter=Timeout(), sleep=lambda _: asyncio.sleep(0))
    result = await read(database, run.project_id, run.id)
    assert result["status"] == "paused_quota"
    assert len(result["usage"]) == 1 and result["usage"][0]["outcome"] == "ambiguous"
    assert result["usage"][0]["error_category"] == "timeout"


async def test_unknown_429_exhausts_retries_then_pauses(database: Database) -> None:
    run, claim = await claimed(database)

    class Limited(MockAdapter):
        async def invoke(self, node, question):
            raise ProviderFailure("rate_limit", retryable=True, quota=True)

    async def fast_wait(delay):
        async with database.sessions.begin() as session:
            await session.execute(update(Run).where(Run.id == run.id).values(next_retry_at=None))
            await session.execute(update(ProviderGate).values(cooldown_until=None))

    await execute(database, claim, adapter=Limited(), sleep=fast_wait, jitter=lambda: 0)
    result = await read(database, run.project_id, run.id)
    assert result["status"] == "paused_quota" and len(result["usage"]) == 3


async def test_reported_usage_overrun_stops_further_dispatch(database: Database) -> None:
    database.settings = database.settings.model_copy(update={"llm_max_input_tokens_per_run": 5000})
    run, claim = await claimed(database)

    class Overrun(MockAdapter):
        async def invoke(self, node, question):
            return Result({"summary": "ok"}, {"input_tokens": 6000})

    await execute(database, claim, adapter=Overrun())
    result = await read(database, run.project_id, run.id)
    assert result["status"] == "failed" and result["stop_reason"] == "reported_budget_exhausted"
    assert len(result["usage"]) == 1 and result["usage"][0]["actual_input_tokens"] == 6000


async def test_gemini_submission_requires_explicit_live_opt_in(database: Database) -> None:
    database.settings = database.settings.model_copy(update={"llm_mode": "gemini"})
    project = await create_project(database, "No live calls", "")
    with pytest.raises(RunConflict, match="allow_live"):
        await submit(database, project.id, "Question", "no-live")


async def test_restart_skips_a_persisted_successful_step(database: Database) -> None:
    run, claim = await claimed(database)
    gate = Gate(database)
    reservation = await gate.reserve(claim, "structured", 2000)
    assert reservation
    await gate.settle(claim, reservation, Result({"summary": "Persisted before crash"}), None, 1)
    async with database.sessions.begin() as session:
        await session.execute(
            update(Job)
            .where(Job.id == claim.id)
            .values(lease_expires_at=func.now() - timedelta(seconds=1))
        )
    replacement = await Queue(database).claim("new-worker")
    assert replacement
    await execute(database, replacement, adapter=MockAdapter())
    result = await read(database, run.project_id, run.id)
    assert result["status"] == "succeeded" and len(result["usage"]) == 2
    assert result["result"]["structured"]["summary"] == "Persisted before crash"


async def test_resume_invalidates_old_job_before_new_dispatch(database: Database) -> None:
    run, claim = await claimed(database)

    class Quota(MockAdapter):
        async def invoke(self, node, question):
            raise ProviderFailure("daily_quota", quota=True)

    await execute(database, claim, adapter=Quota())
    # Resume before the old worker has acknowledged job completion.
    results = await asyncio.gather(
        resume(database, run.project_id, run.id, "same-resume"),
        resume(database, run.project_id, run.id, "same-resume"),
    )
    assert all(r.resume_count == 1 for r in results)
    assert not await Queue(database).heartbeat(claim)
    assert not await Queue(database).finish(claim, "handler_failed")
    async with database.sessions.begin() as session:
        await session.execute(update(ProviderGate).values(cooldown_until=None))
    new = await Queue(database).claim("resumed-worker")
    assert new and new.id != claim.id
    await execute(database, new, adapter=MockAdapter())
    result = await read(database, run.project_id, run.id)
    assert result["status"] == "succeeded" and len(result["usage"]) == 3
