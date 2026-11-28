"""Database invariants, queue concurrency/recovery, and application lifecycle."""

import asyncio
from dataclasses import replace
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from langgraph.checkpoint.base import empty_checkpoint
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from pydantic import SecretStr
from sqlalchemy import func, select, text, update
from sqlalchemy.exc import IntegrityError

from decisionflow.api.app import create_app
from decisionflow.persistence.checkpoints import checkpoint_saver, initialize_checkpoints
from decisionflow.persistence.database import SCHEMA_REVISION, Database
from decisionflow.persistence.models import Base, Job, LLMAttempt, Project, QuotaWindow, Run
from decisionflow.persistence.queue import DeduplicationConflict, Queue
from decisionflow.services.projects import create_project, create_thread
from decisionflow.worker import process_claim, serve

pytestmark = pytest.mark.integration
AUTH = {"Authorization": "Bearer synthetic-integration-token"}


async def project_id(database: Database) -> UUID:
    return (await create_project(database, "Test project", "")).id


async def expire(database: Database, job_id: UUID) -> None:
    async with database.sessions.begin() as session:
        await session.execute(
            update(Job)
            .where(Job.id == job_id)
            .values(lease_expires_at=func.clock_timestamp() - text("interval '1 second'"))
        )


async def test_migrations_constraints_and_metadata(database: Database) -> None:
    assert await database.ready()
    async with database.engine.connect() as connection:
        differences = await connection.run_sync(
            lambda conn: compare_metadata(MigrationContext.configure(conn), Base.metadata)
        )
        assert differences == []
    project = await project_id(database)
    other = await project_id(database)
    thread = await create_thread(database, project, "Thread")
    with pytest.raises(IntegrityError):
        async with database.sessions.begin() as session:
            session.add(Run(project_id=other, thread_id=thread.id, question="Cross-project"))
    async with database.sessions.begin() as session:
        run = Run(project_id=project, thread_id=thread.id, question="First")
        session.add(run)
    with pytest.raises(IntegrityError):
        async with database.sessions.begin() as session:
            session.add(Run(project_id=project, thread_id=thread.id, question="Duplicate active"))
    async with database.sessions.begin() as session:
        await session.execute(update(Run).where(Run.id == run.id).values(status="failed"))
        session.add(Run(project_id=project, thread_id=thread.id, question="New run"))
    with pytest.raises(IntegrityError):
        async with database.sessions.begin() as session:
            session.add(Job(project_id=other, run_id=run.id, kind="run", dedup_key="bad-scope"))
    with pytest.raises(IntegrityError):
        async with database.sessions.begin() as session:
            session.add(
                Job(project_id=project, kind="diagnostic", dedup_key="invalid", status="running")
            )
    with pytest.raises(IntegrityError):
        async with database.sessions.begin() as session:
            session.add(
                LLMAttempt(
                    run_id=run.id,
                    node="test",
                    attempt=1,
                    model="mock",
                    reserved_input_tokens=-1,
                    reserved_output_tokens=0,
                )
            )
    with pytest.raises(IntegrityError):
        async with database.sessions.begin() as session:
            session.add(
                QuotaWindow(
                    provider_label="synthetic",
                    window_start=func.now(),
                    reserved_requests=-1,
                )
            )


async def test_checkpoint_readback_and_readiness(database: Database) -> None:
    config = {"configurable": {"thread_id": str(uuid4()), "checkpoint_ns": ""}}
    checkpoint = empty_checkpoint()
    checkpoint["channel_values"] = {"question": "Persist this"}
    async with checkpoint_saver(database.settings) as saver:
        saved = await saver.aput(
            config, checkpoint, {"source": "input", "step": 0, "parents": {}}, {}
        )
    async with checkpoint_saver(database.settings) as saver:
        result = await saver.aget_tuple(saved)
        assert result is not None
        assert result.checkpoint["channel_values"]["question"] == "Persist this"
    await initialize_checkpoints(database.settings)  # Setup is idempotent.
    async with database.engine.begin() as connection:
        await connection.execute(text("UPDATE alembic_version SET version_num='old'"))
    try:
        assert not await database.ready()
    finally:
        async with database.engine.begin() as connection:
            await connection.execute(
                text("UPDATE alembic_version SET version_num=:revision"),
                {"revision": SCHEMA_REVISION},
            )
    latest = len(AsyncPostgresSaver.MIGRATIONS) - 1
    async with database.engine.begin() as connection:
        await connection.execute(
            text("DELETE FROM checkpoints.checkpoint_migrations WHERE v=:v"), {"v": latest}
        )
    try:
        assert not await database.ready()
    finally:
        await initialize_checkpoints(database.settings)
    assert await database.ready()


async def test_deduplication_and_concurrent_claims(database: Database) -> None:
    queue = Queue(database)
    project = await project_id(database)
    ids = await asyncio.gather(*(queue.enqueue(project, "same-key") for _ in range(4)))
    assert len(set(ids)) == 1
    with pytest.raises(DeduplicationConflict):
        await queue.enqueue(project, "same-key", max_attempts=2)
    claims = await asyncio.gather(queue.claim("one"), queue.claim("two"))
    assert sum(claim is not None for claim in claims) == 1
    claim = next(claim for claim in claims if claim is not None)
    assert await queue.finish(claim)
    assert not await queue.finish(claim)
    assert await queue.enqueue(project, "same-key") == ids[0]
    for index in range(4):
        await queue.enqueue(project, f"job-{index}")
    claims = await asyncio.gather(*(queue.claim(f"worker-{i}") for i in range(4)))
    assert len({claim.id for claim in claims if claim}) == 4


async def test_skip_locked_and_project_dedup_scope(database: Database) -> None:
    queue = Queue(database)
    first = await queue.enqueue(await project_id(database), "shared-key")
    second = await queue.enqueue(await project_id(database), "shared-key")
    async with database.sessions.begin() as session:
        await session.scalar(select(Job).where(Job.id == first).with_for_update())
        claim = await asyncio.wait_for(queue.claim("other-worker"), timeout=2)
        assert claim is not None and claim.id == second


async def test_expiry_fences_old_worker_and_recovers_after_reconnect(database: Database) -> None:
    queue = Queue(database)
    job_id = await queue.enqueue(await project_id(database), "recover")
    old = await queue.claim("old")
    assert old is not None
    assert await queue.heartbeat(old)
    assert not await queue.heartbeat(replace(old, token=uuid4()))
    await expire(database, job_id)
    assert not await queue.finish(old)
    assert not await queue.heartbeat(old)
    # A separate process/connection pool sees the same durable claim state.
    replacement = Database(database.settings)
    try:
        new = await Queue(replacement).claim("new")
        assert new is not None and new.id == old.id
        assert new.token != old.token and new.attempt == 2
        assert not await queue.finish(old)
        assert not await queue.heartbeat(old)
        assert await Queue(replacement).finish(new)
    finally:
        await replacement.close()


async def test_retry_delay_and_exhaustion(database: Database) -> None:
    queue = Queue(database)
    job_id = await queue.enqueue(await project_id(database), "bounded", max_attempts=2)
    first = await queue.claim("first")
    assert first
    assert await queue.finish(first, "private exception", delay_seconds=60)
    assert await queue.claim("too-early") is None
    async with database.sessions.begin() as session:
        await session.execute(update(Job).where(Job.id == job_id).values(available_at=func.now()))
    second = await queue.claim("second")
    assert second and second.attempt == 2
    await expire(database, job_id)
    assert await queue.claim("third") is None
    async with database.sessions() as session:
        job = await session.get(Job, job_id)
        assert job is not None and job.status == "failed" and job.attempts == 2
        assert job.last_error == "attempts_exhausted"
        assert job.lease_token is None


async def test_worker_diagnostic_failure_and_cancellation(database: Database) -> None:
    queue = Queue(database)
    project = await project_id(database)
    job_id = await queue.enqueue(project, "diagnostic")
    await serve(database.settings, asyncio.Event(), once=True)
    async with database.sessions() as session:
        job = await session.get(Job, job_id)
        assert job is not None and job.status == "succeeded" and job.attempts == 1
    await queue.enqueue(project, "failure", max_attempts=1)
    claim = await queue.claim("worker")
    assert claim

    async def fail(claim: object) -> None:
        raise ValueError("should never be stored")

    assert await process_claim(queue, claim, fail)
    async with database.sessions() as session:
        job = await session.get(Job, claim.id)
        assert job and job.status == "failed" and job.last_error == "handler_failed"
    await queue.enqueue(project, "cancel")
    claim = await queue.claim("worker")
    assert claim
    entered = asyncio.Event()
    cancelled = asyncio.Event()

    async def block(claim: object) -> None:
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    task = asyncio.create_task(process_claim(queue, claim, block))
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert cancelled.is_set()
    await expire(database, claim.id)
    assert await queue.claim("replacement") is not None


async def test_api_database_lifecycle_and_validation(database: Database) -> None:
    settings = database.settings.model_copy(
        update={"operator_api_token": SecretStr("synthetic-integration-token")}
    )
    app = create_app(settings)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client,
    ):
        assert (await client.get("/health/ready", headers=AUTH)).status_code == 200
        assert (await client.post("/api/v1/projects", json={"name": "Private"})).status_code == 401
        response = await client.post("/api/v1/projects", json={"name": "  Example  "}, headers=AUTH)
        assert response.status_code == 201
        project = response.json()
        assert project["name"] == "Example" and project["created_at"].endswith("Z")
        response = await client.post(
            f"/api/v1/projects/{project['id']}/threads", json={"title": "Thread"}, headers=AUTH
        )
        assert response.status_code == 201
        assert response.json()["project_id"] == project["id"]
        response = await client.post(
            f"/api/v1/projects/{uuid4()}/threads", json={"title": "Missing"}, headers=AUTH
        )
        assert response.status_code == 404
        for payload in (
            {"name": " "},
            {"name": "x" * 201},
            {"name": "a\x00b"},
            {"name": "x", "unexpected": True},
        ):
            assert (
                await client.post("/api/v1/projects", json=payload, headers=AUTH)
            ).status_code == 422
    assert app.state.database is None
    async with database.sessions() as session:
        assert (
            await session.scalars(select(Project).where(Project.id == UUID(project["id"])))
        ).one()


async def test_downgrade_and_clean_reupgrade(database: Database) -> None:
    config = Config(str(Path(__file__).resolve().parents[2] / "alembic.ini"))
    await database.close()
    await asyncio.to_thread(command.downgrade, config, "base")
    assert not await database.ready()
    await asyncio.to_thread(command.upgrade, config, "head")
    assert await database.ready()  # Checkpoint schema survived the application downgrade.


async def test_runtime_role_can_operate_but_cannot_migrate(database: Database) -> None:
    from sqlalchemy.engine import make_url

    from decisionflow.persistence.roles import initialize_runtime_role

    settings = database.settings.model_copy(
        update={"database_runtime_password": SecretStr("synthetic-runtime-password")}
    )
    await initialize_runtime_role(settings)
    url = make_url(settings.database_url.get_secret_value()).set(
        username="decisionflow_app", password="synthetic-runtime-password"
    )
    runtime = Database(
        settings.model_copy(
            update={"database_url": SecretStr(url.render_as_string(hide_password=False))}
        )
    )
    try:
        assert await runtime.ready()
        project = await project_id(runtime)
        queue = Queue(runtime)
        await queue.enqueue(project, "restricted-job")
        claim = await queue.claim("restricted-worker")
        assert claim and await queue.finish(claim)
        async with checkpoint_saver(runtime.settings) as saver:
            checkpoint = empty_checkpoint()
            saved = await saver.aput(
                {"configurable": {"thread_id": str(uuid4()), "checkpoint_ns": ""}},
                checkpoint,
                {"source": "input", "step": 0, "parents": {}},
                {},
            )
            assert await saver.aget_tuple(saved) is not None
        from sqlalchemy.exc import ProgrammingError

        for statement in (
            "CREATE TABLE public.forbidden (id integer)",
            "CREATE TABLE checkpoints.forbidden (id integer)",
            "UPDATE alembic_version SET version_num='bad'",
        ):
            with pytest.raises(ProgrammingError):
                async with runtime.engine.begin() as connection:
                    await connection.execute(text(statement))
    finally:
        await runtime.close()


async def test_heartbeat_extends_lease_during_work_and_lease_loss_cancels(
    database: Database,
) -> None:
    from unittest.mock import AsyncMock, patch

    queue = Queue(database)
    await queue.enqueue(await project_id(database), "heartbeat")
    claim = await queue.claim("worker")
    assert claim
    async with database.sessions.begin() as session:
        initial_expiry = await session.scalar(
            select(Job.lease_expires_at).where(Job.id == claim.id)
        )

    async def work(claim: object) -> None:
        await asyncio.sleep(2.2)  # One renewal at lease/3, not an expiry wait.
        async with database.sessions() as session:
            expiry = await session.scalar(select(Job.lease_expires_at).where(Job.id == claim_id))
            assert expiry is not None and initial_expiry is not None and expiry > initial_expiry

    claim_id = claim.id
    assert await process_claim(queue, claim, work)
    # A second claim verifies that losing a renewal cancels active work.
    await queue.enqueue(claim.project_id, "lost-lease")
    second = await queue.claim("worker")
    assert second
    cancelled = asyncio.Event()

    async def block(claim: object) -> None:
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    with patch.object(queue, "heartbeat", new_callable=AsyncMock, return_value=False):
        assert not await process_claim(queue, second, block)
    assert cancelled.is_set()
    assert initial_expiry is not None


async def test_worker_stops_idle_and_with_claim(database: Database) -> None:
    from unittest.mock import patch

    stop = asyncio.Event()
    task = asyncio.create_task(serve(database.settings, stop))
    stop.set()
    await asyncio.wait_for(task, timeout=1)
    queue = Queue(database)
    job_id = await queue.enqueue(await project_id(database), "shutdown")
    entered = asyncio.Event()
    cancelled = asyncio.Event()

    async def processing(queue: Queue, claim: object) -> bool:
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()
        return True

    stop = asyncio.Event()
    with patch("decisionflow.worker.process_claim", side_effect=processing):
        task = asyncio.create_task(serve(database.settings, stop))
        await asyncio.wait_for(entered.wait(), timeout=1)
        stop.set()
        await asyncio.wait_for(task, timeout=1)
    assert cancelled.is_set()
    await expire(database, job_id)
    assert await queue.claim("replacement") is not None


async def test_cli_and_worker_process(database: Database) -> None:
    import sys

    project = await project_id(database)
    environment = {
        "DATABASE_URL": database.settings.database_url.get_secret_value(),
        "LLM_MODE": "mock",
    }
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "decisionflow.cli",
        "enqueue-diagnostic",
        "--project-id",
        str(project),
        "--key",
        "cli-process",
        env=environment,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=10)
    assert process.returncode == 0, stderr.decode()
    assert "Diagnostic job:" in stdout.decode()
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "decisionflow.worker",
        "--once",
        env=environment,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    _, stderr = await asyncio.wait_for(process.communicate(), timeout=10)
    assert process.returncode == 0, stderr.decode()
    async with database.sessions() as session:
        job = (await session.scalars(select(Job).where(Job.dedup_key == "cli-process"))).one()
        assert job.status == "succeeded"


async def test_killed_process_claim_is_recoverable(database: Database) -> None:
    import sys

    queue = Queue(database)
    job_id = await queue.enqueue(await project_id(database), "killed-process")
    code = """
import asyncio
from decisionflow.config import Settings
from decisionflow.persistence.database import SCHEMA_REVISION, Database
from decisionflow.persistence.queue import Queue
async def main():
    database = Database(Settings())
    claim = await Queue(database).claim('doomed-process')
    print(claim.id, flush=True)
    await asyncio.Event().wait()
asyncio.run(main())
"""
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        code,
        env={"DATABASE_URL": database.settings.database_url.get_secret_value()},
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        assert process.stdout is not None
        line = await asyncio.wait_for(process.stdout.readline(), timeout=5)
        assert line.decode().strip() == str(job_id)
        process.kill()
        await process.wait()
        await expire(database, job_id)
        recovered = await queue.claim("surviving-process")
        assert recovered and recovered.attempt == 2 and recovered.id == job_id
        assert await queue.finish(recovered)
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()


@pytest.mark.parametrize("status", ["running", "cancelled"])
@pytest.mark.parametrize("crash", [False, True])
async def test_exhausted_job_updates_only_active_run(
    database: Database, status: str, crash: bool
) -> None:
    project = await project_id(database)
    thread = await create_thread(database, project, "Failure handling")
    async with database.sessions.begin() as session:
        run = Run(project_id=project, thread_id=thread.id, question="Diagnostic", status=status)
        session.add(run)
    queue = Queue(database)
    job_id = await queue.enqueue(
        project, "run-exhaustion", kind="run", run_id=run.id, max_attempts=1
    )
    claim = await queue.claim("worker")
    assert claim
    if crash:
        await expire(database, job_id)
        assert await queue.claim("replacement") is None
    else:
        assert await queue.finish(claim, "handler_failed")
    async with database.sessions() as session:
        stored = await session.get(Run, run.id)
        assert stored and stored.status == ("failed" if status == "running" else "cancelled")
