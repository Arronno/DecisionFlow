"""Extraction snapshots, project scope, version chains and lease recovery."""

import asyncio
import io
from datetime import timedelta
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
from sqlalchemy import func, select, text, update
from sqlalchemy.exc import DBAPIError, IntegrityError

from decisionflow.api.app import create_app
from decisionflow.knowledge.staging import DocumentError, request_extraction, submit
from decisionflow.knowledge.worker import execute
from decisionflow.llm.gate import LostClaim
from decisionflow.persistence.models import Document, DocumentSnapshot, Job
from decisionflow.persistence.queue import Queue
from decisionflow.services.projects import create_project
from decisionflow.services.runs import ScopedNotFound
from decisionflow.worker import process_claim, serve

pytestmark = pytest.mark.integration


async def body(data):
    yield data


def pdf_data(*, blank=False, encrypted=False):
    writer = PdfWriter()
    page = writer.add_blank_page(width=300, height=300)
    if not blank:
        page[NameObject("/Resources")] = DictionaryObject(
            {
                NameObject("/Font"): DictionaryObject(
                    {
                        NameObject("/F1"): DictionaryObject(
                            {
                                NameObject("/Type"): NameObject("/Font"),
                                NameObject("/Subtype"): NameObject("/Type1"),
                                NameObject("/BaseFont"): NameObject("/Helvetica"),
                            }
                        )
                    }
                )
            }
        )
        stream = DecodedStreamObject()
        stream.set_data(b"BT /F1 12 Tf 20 200 Td (Synthetic PDF text) Tj ET")
        page.replace_contents(stream)
    if encrypted:
        writer.encrypt("synthetic")
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


@pytest.mark.parametrize(
    "name,media,data,expected",
    [
        ("note.txt", "text/plain", b"Hello\r\nWorld  ", "Hello\nWorld"),
        ("note.md", "text/markdown", b"# Title\nHello", "# Title\nHello"),
        ("note.pdf", "application/pdf", pdf_data(), "Synthetic PDF text"),
    ],
)
async def test_upload_worker_and_scoped_text_api(database, name, media, data, expected):
    settings = database.settings.model_copy(update={"operator_api_token": SecretStr("extract")})
    project = await create_project(database, "Extraction", "")
    app = create_app(settings)
    headers = {
        "Authorization": "Bearer extract",
        "Idempotency-Key": "upload",
        "Content-Type": media,
    }
    path = f"/api/v1/projects/{project.id}/documents"
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client,
    ):
        response = await client.post(path, params={"filename": name}, content=data, headers=headers)
        assert response.status_code == 202, response.text
        identity = response.json()["id"]
        assert response.json()["version"] == 1
        assert (await client.get(f"{path}/{identity}/text", headers=headers)).status_code == 409
        await serve(settings, asyncio.Event(), once=True)
        status = (await client.get(f"{path}/{identity}", headers=headers)).json()
        assert status["status"] == "extracted" and status["searchable"] is False
        extracted = await client.get(f"{path}/{identity}/text", headers=headers)
        assert extracted.status_code == 200
        assert extracted.json()["text"] == expected
        segment = extracted.json()["segments"][0]
        assert expected[segment["start"] : segment["end"]] == expected
        assert segment["page"] == (1 if media == "application/pdf" else None)
        assert (
            await client.get(
                f"/api/v1/projects/{uuid4()}/documents/{identity}/text", headers=headers
            )
        ).status_code == 404


async def test_revisions_preserve_prior_immutable_snapshot_and_idempotency(database):
    project = await create_project(database, "Versioned", "")
    first = await submit(database, project.id, "a.txt", "text/plain", "v1", body(b"Version one"))
    await serve(database.settings, asyncio.Event(), once=True)
    second = await submit(
        database, project.id, "a.txt", "text/plain", "v2", body(b"Version two"), first.id
    )
    replay = await submit(
        database, project.id, "a.txt", "text/plain", "v2", body(b"Version two"), first.id
    )
    assert (
        replay.id == second.id and second.version == 2 and second.previous_document_id == first.id
    )
    await serve(database.settings, asyncio.Event(), once=True)
    with pytest.raises(DocumentError, match="version_already_superseded"):
        await submit(database, project.id, "a.txt", "text/plain", "fork", body(b"Third"), first.id)
    with pytest.raises(DocumentError, match="idempotency_conflict"):
        await submit(database, project.id, "a.txt", "text/plain", "v2", body(b"Version two"))
    async with database.sessions() as session:
        snapshots = (
            await session.scalars(select(DocumentSnapshot).order_by(DocumentSnapshot.created_at))
        ).all()
        assert [s.text for s in snapshots] == ["Version one", "Version two"]
    async with database.sessions.begin() as session:
        with pytest.raises(DBAPIError, match="append-only"):
            await session.execute(text("UPDATE document_snapshots SET text='changed'"))


async def test_cross_project_revision_and_snapshot_constraints(database):
    project = await create_project(database, "First", "")
    other = await create_project(database, "Second", "")
    first = await submit(database, project.id, "a.txt", "text/plain", "first", body(b"hello"))
    with pytest.raises(ScopedNotFound):
        await submit(database, other.id, "a.txt", "text/plain", "second", body(b"hello"), first.id)
    with pytest.raises(DocumentError, match="version_identity_mismatch"):
        await submit(
            database, project.id, "b.txt", "text/plain", "rename", body(b"hello"), first.id
        )
    async with database.sessions.begin() as session:
        session.add(
            Document(
                project_id=other.id,
                filename="a.txt",
                media_type="text/plain",
                content_hash="0" * 64,
                size_bytes=1,
                idempotency_key="bad",
                version=2,
                previous_document_id=first.id,
            )
        )
        with pytest.raises(IntegrityError):
            await session.flush()
    async with database.sessions.begin() as session:
        session.add(
            DocumentSnapshot(
                project_id=other.id,
                document_id=first.id,
                extractor_version="test",
                text="hi",
                text_hash="0" * 64,
                segments=[],
            )
        )
        with pytest.raises(IntegrityError):
            await session.flush()


@pytest.mark.parametrize(
    "data,error",
    [
        (b"%PDF-broken", "invalid_pdf"),
        (pdf_data(blank=True), "pdf_page_without_text"),
        (pdf_data(encrypted=True), "encrypted_pdf"),
    ],
)
async def test_pdf_rejection_persists_safe_failure_and_no_snapshot(database, data, error):
    project = await create_project(database, "Rejected", "")
    doc = await submit(database, project.id, "a.pdf", "application/pdf", "pdf", body(data))
    await serve(database.settings, asyncio.Event(), once=True)
    async with database.sessions() as session:
        current = await session.get(Document, doc.id)
        assert current.status == "failed" and current.error_category == error
        assert await session.scalar(select(func.count()).select_from(DocumentSnapshot)) == 0


async def test_legacy_staged_document_can_be_queued_once(database):
    project = await create_project(database, "Legacy", "")
    doc = await submit(
        database, project.id, "a.txt", "text/plain", "legacy", body(b"Legacy staged file")
    )
    async with database.sessions.begin() as session:
        await session.execute(update(Document).where(Document.id == doc.id).values(status="staged"))
        await session.execute(
            update(Job).where(Job.document_id == doc.id).values(status="succeeded")
        )
    first, second = await asyncio.gather(
        request_extraction(database, project.id, doc.id),
        request_extraction(database, project.id, doc.id),
    )
    assert first.status == second.status == "queued"
    await serve(database.settings, asyncio.Event(), once=True)
    assert (await request_extraction(database, project.id, doc.id)).status == "extracted"
    async with database.sessions() as session:
        assert await session.scalar(select(func.count()).select_from(DocumentSnapshot)) == 1
        assert await session.scalar(select(func.count()).select_from(Job)) == 2


async def test_snapshot_commit_is_idempotent_after_claim_recovery(database):
    project = await create_project(database, "Recover", "")
    await submit(database, project.id, "a.txt", "text/plain", "recovery", body(b"Recoverable"))
    queue = Queue(database)
    old = await queue.claim("old")
    await execute(database, old)
    async with database.sessions.begin() as session:
        await session.execute(
            update(Job)
            .where(Job.id == old.id)
            .values(lease_expires_at=func.now() - timedelta(seconds=1))
        )
    replacement = await queue.claim("new")
    with pytest.raises(LostClaim):
        await execute(database, old)
    assert await process_claim(queue, replacement, lambda c: execute(database, c))
    async with database.sessions() as session:
        assert await session.scalar(select(func.count()).select_from(DocumentSnapshot)) == 1


async def test_lease_loss_during_extraction_cannot_publish_snapshot(database, monkeypatch):
    import decisionflow.knowledge.worker as module
    from decisionflow.knowledge.extractor import extract_bytes

    project = await create_project(database, "Lease", "")
    await submit(database, project.id, "a.txt", "text/plain", "lease", body(b"Hello"))
    queue = Queue(database)
    old = await queue.claim("old")
    started, release = asyncio.Event(), asyncio.Event()
    original = module.extract

    async def delayed(*args):
        started.set()
        await release.wait()
        return extract_bytes(b"Hello", "text/plain", 200, 1000)

    monkeypatch.setattr(module, "extract", delayed)
    task = asyncio.create_task(execute(database, old))
    await asyncio.wait_for(started.wait(), 5)
    async with database.sessions.begin() as session:
        await session.execute(
            update(Job)
            .where(Job.id == old.id)
            .values(lease_expires_at=func.now() - timedelta(seconds=1))
        )
    replacement = await queue.claim("replacement")
    release.set()
    with pytest.raises(LostClaim):
        await task
    async with database.sessions() as session:
        assert await session.scalar(select(func.count()).select_from(DocumentSnapshot)) == 0
    monkeypatch.setattr(module, "extract", original)
    await execute(database, replacement)
    async with database.sessions() as session:
        assert await session.scalar(select(func.count()).select_from(DocumentSnapshot)) == 1


async def test_revision_and_legacy_extraction_http_routes(database):
    settings = database.settings.model_copy(update={"operator_api_token": SecretStr("revision")})
    app = create_app(settings)
    project = await create_project(database, "API revisions", "")
    path = f"/api/v1/projects/{project.id}/documents"
    headers = {
        "Authorization": "Bearer revision",
        "Idempotency-Key": "v1",
        "Content-Type": "text/plain",
    }
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client,
    ):
        first = (
            await client.post(path, params={"filename": "a.txt"}, content=b"One", headers=headers)
        ).json()
        await serve(settings, asyncio.Event(), once=True)
        second = await client.post(
            path,
            params={"filename": "a.txt", "previous_document_id": first["id"]},
            content=b"Two",
            headers={**headers, "Idempotency-Key": "v2"},
        )
        assert second.status_code == 202 and second.json()["version"] == 2
        assert second.json()["previous_document_id"] == first["id"]
        await serve(settings, asyncio.Event(), once=True)
        assert (await client.get(path + "/" + first["id"] + "/text", headers=headers)).json()[
            "text"
        ] == "One"
        assert (await client.post(path + "/" + first["id"] + "/extract", headers=headers)).json()[
            "status"
        ] == "extracted"
        assert (
            await client.post(
                f"/api/v1/projects/{uuid4()}/documents/{first['id']}/extract", headers=headers
            )
        ).status_code == 404
