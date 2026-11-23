"""Bounded API uploads, durable staging jobs, scope and lease recovery."""

import asyncio
from datetime import timedelta
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError

from decisionflow.api.app import create_app
from decisionflow.knowledge.staging import DocumentError, staged_path, submit
from decisionflow.knowledge.worker import execute
from decisionflow.llm.gate import LostClaim
from decisionflow.persistence.models import Document, Job
from decisionflow.persistence.queue import Queue
from decisionflow.services.projects import create_project
from decisionflow.worker import process_claim, serve

pytestmark = pytest.mark.integration


async def body(data=b"# Synthetic document\nUntrusted text"):
    yield data


async def document(database, key="document"):
    project = await create_project(database, "Documents", "")
    return await submit(database, project.id, "note.md", "text/markdown", key, body())


async def test_upload_to_staged_status_api_scope_and_idempotency(database):
    settings = database.settings.model_copy(
        update={"operator_api_token": SecretStr("document-token")}
    )
    app = create_app(settings)
    headers = {
        "Authorization": "Bearer document-token",
        "Idempotency-Key": "upload-1",
        "Content-Type": "text/plain",
    }
    project = await create_project(database, "Upload project", "")
    path = f"/api/v1/projects/{project.id}/documents"
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client,
    ):
        assert (
            await client.post(path, params={"filename": "a.txt"}, content=b"hello")
        ).status_code == 401
        response = await client.post(
            path, params={"filename": "a.txt"}, content=b"hello", headers=headers
        )
        assert response.status_code == 202, response.text
        metadata = response.json()
        assert metadata["status"] == "queued"
        assert "upload_directory" not in metadata
        assert (
            await client.post(path, params={"filename": "a.txt"}, content=b"hello", headers=headers)
        ).json() == metadata
        assert (
            await client.post(
                path, params={"filename": "a.txt"}, content=b"different", headers=headers
            )
        ).status_code == 409
        assert (
            await client.get(
                f"/api/v1/projects/{uuid4()}/documents/{metadata['id']}", headers=headers
            )
        ).status_code == 404
        await serve(settings, asyncio.Event(), once=True)
        status = (await client.get(path + "/" + metadata["id"], headers=headers)).json()
        assert status["status"] == "extracted" and status["validated_at"] is not None
        assert status["searchable"] is False and status["job"]["status"] == "succeeded"
    async with database.sessions() as session:
        assert await session.scalar(select(func.count()).select_from(Document)) == 1
        assert await session.scalar(select(func.count()).select_from(Job)) == 1
    assert len(list(settings.upload_directory.glob("*.upload"))) == 1
    assert next(settings.upload_directory.glob("*.upload")).stat().st_mode & 0o777 == 0o600
    assert not list(settings.upload_directory.glob("*.part"))


async def test_stream_limit_and_invalid_content_leave_no_queued_metadata(database):
    project = await create_project(database, "Bounded", "")
    database.settings = database.settings.model_copy(update={"document_max_bytes": 5})
    with pytest.raises(DocumentError, match="document_too_large"):
        await submit(database, project.id, "a.txt", "text/plain", "size", body(b"123456"))
    with pytest.raises(DocumentError, match="invalid_utf8"):
        await submit(database, project.id, "a.txt", "text/plain", "binary", body(b"\xff"))
    assert not list(database.settings.upload_directory.glob("*"))
    async with database.sessions() as session:
        assert await session.scalar(select(func.count()).select_from(Document)) == 0


@pytest.mark.parametrize(
    "change,error",
    [
        ("replace", "staged_content_changed"),
        ("missing", "staged_file_missing"),
        ("symlink", "invalid_staged_file"),
    ],
)
async def test_worker_rejects_changed_missing_or_symlinked_content(database, change, error):
    doc = await document(database)
    path = staged_path(database.settings.upload_directory.resolve(), doc.id)
    if change == "replace":
        path.write_text("different")
    elif change == "missing":
        path.unlink()
    else:
        path.unlink()
        path.symlink_to(path.parent / "missing-target")
    queue = Queue(database)
    claim = await queue.claim("worker")
    assert await process_claim(queue, claim, lambda c: execute(database, c))
    async with database.sessions() as session:
        result = await session.get(Document, doc.id)
        assert result.status == "failed" and result.error_category == error


async def test_reclaimed_worker_fences_old_claim_and_replays_staged_document(database):
    doc = await document(database)
    queue = Queue(database)
    old = await queue.claim("old")
    await execute(database, old)
    async with database.sessions.begin() as session:
        await session.execute(
            update(Job)
            .where(Job.id == old.id)
            .values(lease_expires_at=func.now() - timedelta(seconds=1))
        )
    new = await queue.claim("new")
    with pytest.raises(LostClaim):
        await execute(database, old)
    assert await process_claim(queue, new, lambda c: execute(database, c))
    async with database.sessions() as session:
        assert (await session.get(Document, doc.id)).status == "extracted"


async def test_concurrent_upload_replay_and_cross_project_fk(database):
    project = await create_project(database, "Concurrent", "")
    first, second = await asyncio.gather(
        submit(database, project.id, "a.txt", "text/plain", "same", body(b"hello")),
        submit(database, project.id, "a.txt", "text/plain", "same", body(b"hello")),
    )
    assert first.id == second.id
    assert len(list(database.settings.upload_directory.glob("*.upload"))) == 1
    other = await create_project(database, "Other", "")
    async with database.sessions.begin() as session:
        session.add(
            Job(project_id=other.id, document_id=first.id, kind="ingestion", dedup_key="invalid")
        )
        with pytest.raises(IntegrityError):
            await session.flush()


async def test_exhausted_ingestion_claim_marks_document_failed(database):
    doc = await document(database)
    queue = Queue(database)
    claim = await queue.claim("worker")
    async with database.sessions.begin() as session:
        await session.execute(update(Job).where(Job.id == claim.id).values(max_attempts=1))
    assert await queue.finish(claim, "handler_failed")
    async with database.sessions() as session:
        assert (await session.get(Document, doc.id)).error_category == "attempts_exhausted"


async def test_interrupted_and_timed_out_uploads_remove_partial_files(database):
    project = await create_project(database, "Interrupted", "")

    async def interrupted():
        yield b"some text"
        raise RuntimeError("Synthetic disconnected stream")

    with pytest.raises(RuntimeError):
        await submit(database, project.id, "a.txt", "text/plain", "disconnect", interrupted())
    database.settings = database.settings.model_copy(
        update={"document_upload_timeout_seconds": 0.01}
    )

    async def slow():
        yield b"some text"
        await asyncio.sleep(1)

    with pytest.raises(DocumentError, match="upload_timeout"):
        await submit(database, project.id, "a.txt", "text/plain", "slow", slow())
    assert not list(database.settings.upload_directory.glob("*"))


async def test_api_streaming_limit_invalid_filename_and_media(database):
    settings = database.settings.model_copy(
        update={"operator_api_token": SecretStr("limit"), "document_max_bytes": 5}
    )
    app = create_app(settings)
    project = await create_project(database, "Policy", "")
    path = f"/api/v1/projects/{project.id}/documents"
    headers = {
        "Authorization": "Bearer limit",
        "Idempotency-Key": "limit",
        "Content-Type": "text/plain",
    }

    async def oversized():
        yield b"123"
        yield b"456"

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client,
    ):
        assert (
            await client.post(
                path, params={"filename": "a.txt"}, headers=headers, content=oversized()
            )
        ).status_code == 413
        assert (
            await client.post(path, params={"filename": "../a.txt"}, headers=headers, content=b"ok")
        ).status_code == 422
        assert (
            await client.post(
                path,
                params={"filename": "a.txt"},
                headers={**headers, "Content-Type": "application/zip"},
                content=b"ok",
            )
        ).status_code == 415
        assert (
            await client.post(
                f"/api/v1/projects/{uuid4()}/documents",
                params={"filename": "a.txt"},
                headers=headers,
                content=b"ok",
            )
        ).status_code == 404
    assert not list(settings.upload_directory.glob("*"))
