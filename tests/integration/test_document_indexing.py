"""Transactional pgvector indexes, cache isolation, API scope and lease recovery."""

import asyncio
from datetime import timedelta
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from tokenizers import Tokenizer, models, pre_tokenizers

from decisionflow import worker
from decisionflow.api.app import create_app
from decisionflow.knowledge.errors import DocumentError
from decisionflow.knowledge.indexing import execute, request_index
from decisionflow.knowledge.staging import submit
from decisionflow.llm.gate import LostClaim
from decisionflow.persistence.models import (
    DocumentChunk,
    DocumentIndex,
    DocumentSnapshot,
    EmbeddingCache,
    Job,
)
from decisionflow.persistence.queue import Queue
from decisionflow.services.projects import create_project

pytestmark = pytest.mark.integration


class FakeEmbedder:
    def __init__(self):
        self.calls = []

    def prepare(self):
        tokenizer = Tokenizer(models.WordPiece({"[UNK]": 0, "word": 1}, unk_token="[UNK]"))
        tokenizer.pre_tokenizer = pre_tokenizers.Whitespace()
        return tokenizer

    def embed(self, texts):
        self.calls.append(texts)
        return [[1.0] + [0.0] * 383 for text in texts]


async def body(data):
    yield data


async def extracted(database, project=None, key="doc", data=b"word " * 500):
    project = project or (await create_project(database, "Indexed", "")).id
    doc = await submit(database, project, "a.txt", "text/plain", key, body(data))
    await worker.serve(database.settings, asyncio.Event(), once=True)
    return doc


async def process(database, index, backend):
    queue = Queue(database)
    async with database.sessions() as session:
        identity = await session.scalar(
            select(Job.id).where(Job.index_id == index.id, Job.status == "queued")
        )
    claim = await queue.claim("index-worker", identity)
    assert claim
    assert await worker.process_claim(queue, claim, lambda c: execute(database, c, backend))


async def test_atomic_chunks_vectors_replay_and_project_cache_scope(database):
    doc = await extracted(database)
    index = await request_index(database, doc.project_id, doc.id)
    assert (await request_index(database, doc.project_id, doc.id)).id == index.id
    backend = FakeEmbedder()
    await process(database, index, backend)
    async with database.sessions() as session:
        pieces = (
            await session.scalars(select(DocumentChunk).order_by(DocumentChunk.position))
        ).all()
        snapshot = await session.scalar(
            select(DocumentSnapshot).where(DocumentSnapshot.document_id == doc.id)
        )
        assert len(pieces) == 3
        assert all(snapshot.text[p.start_offset : p.end_offset] == p.text for p in pieces)
        assert await session.scalar(select(func.count()).select_from(EmbeddingCache)) == 2
        distance = await session.scalar(
            select(EmbeddingCache.embedding.cosine_distance([1.0] + [0.0] * 383)).limit(1)
        )
        assert abs(distance) < 1e-6
    sibling = await extracted(database, doc.project_id, "sibling")
    await process(database, await request_index(database, sibling.project_id, sibling.id), backend)
    assert len(backend.calls) == 1
    other = await extracted(database)
    await process(database, await request_index(database, other.project_id, other.id), backend)
    assert len(backend.calls) == 2


async def test_index_api_worker_and_scoped_status(database, monkeypatch):
    doc = await extracted(database)
    settings = database.settings.model_copy(update={"operator_api_token": SecretStr("index")})

    async def handler(db, claim, provider):
        await execute(db, claim, FakeEmbedder())

    monkeypatch.setattr(worker, "execute_indexing", handler)
    app = create_app(settings)
    headers = {"Authorization": "Bearer index"}
    path = f"/api/v1/projects/{doc.project_id}/documents/{doc.id}/indexes"
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client,
    ):
        assert (await client.post(path)).status_code == 401
        response = await client.post(path, headers=headers)
        assert response.status_code == 202
        identity = response.json()["id"]
        await worker.serve(settings, asyncio.Event(), once=True)
        result = (await client.get(path + "/" + identity, headers=headers)).json()
        assert result["status"] == "ready" and result["dimensions"] == 384
        assert result["searchable"] is False and len(result["chunks"]) == 3
        assert (
            await client.get(
                f"/api/v1/projects/{uuid4()}/documents/{doc.id}/indexes/{identity}", headers=headers
            )
        ).status_code == 404
        assert (
            await client.get(path + "/" + identity, params={"limit": 101}, headers=headers)
        ).status_code == 422


async def test_missing_model_and_bounded_manual_retries(database):
    doc = await extracted(database)
    for attempt in range(3):
        index = await request_index(database, doc.project_id, doc.id)
        assert index.retry_count == attempt
        # Default cache path is isolated test cwd and has no weights; never download.
        queue = Queue(database)
        claim = await queue.claim("worker")
        assert await worker.process_claim(queue, claim, lambda c: execute(database, c))
        async with database.sessions() as session:
            current = await session.get(DocumentIndex, index.id)
            assert (
                current.status == "failed" and current.error_category == "embedding_cache_missing"
            )
            assert await session.scalar(select(func.count()).select_from(DocumentChunk)) == 0
    with pytest.raises(DocumentError, match="index_retries_exhausted"):
        await request_index(database, doc.project_id, doc.id)


async def test_failed_batch_rolls_back_all_vectors_and_chunks(database):
    database.settings = database.settings.model_copy(update={"embedding_batch_size": 1})
    doc = await extracted(database)
    index = await request_index(database, doc.project_id, doc.id)

    class Failed(FakeEmbedder):
        def embed(self, texts):
            if self.calls:
                raise DocumentError("invalid_embedding")
            return super().embed(texts)

    await process(database, index, Failed())
    async with database.sessions() as session:
        assert (await session.get(DocumentIndex, index.id)).status == "failed"
        assert await session.scalar(select(func.count()).select_from(EmbeddingCache)) == 0
        assert await session.scalar(select(func.count()).select_from(DocumentChunk)) == 0


async def test_stale_claim_and_recovery_preserve_single_index(database):
    doc = await extracted(database)
    await request_index(database, doc.project_id, doc.id)
    queue = Queue(database)
    old = await queue.claim("old")
    backend = FakeEmbedder()
    await execute(database, old, backend)
    async with database.sessions.begin() as session:
        await session.execute(
            update(Job)
            .where(Job.id == old.id)
            .values(lease_expires_at=func.now() - timedelta(seconds=1))
        )
    replacement = await queue.claim("replacement")
    with pytest.raises(LostClaim):
        await execute(database, old, backend)
    await execute(database, replacement, backend)
    assert len(backend.calls) == 1
    async with database.sessions() as session:
        assert await session.scalar(select(func.count()).select_from(DocumentChunk)) == 3


async def test_index_foreign_keys_prevent_cross_project_references(database):
    doc = await extracted(database)
    index = await request_index(database, doc.project_id, doc.id)
    other = await create_project(database, "Other", "")
    async with database.sessions.begin() as session:
        session.add(
            Job(
                project_id=other.id,
                document_id=doc.id,
                index_id=index.id,
                kind="indexing",
                dedup_key="bad",
            )
        )
        with pytest.raises(IntegrityError):
            await session.flush()


async def test_lease_loss_during_embedding_prevents_any_writes(database):
    import threading

    doc = await extracted(database)
    index = await request_index(database, doc.project_id, doc.id)
    started, release = threading.Event(), threading.Event()

    class Slow(FakeEmbedder):
        def embed(self, texts):
            started.set()
            release.wait(5)
            return super().embed(texts)

    queue = Queue(database)
    old = await queue.claim("old")
    task = asyncio.create_task(execute(database, old, Slow()))
    try:
        for _ in range(500):
            if started.is_set():
                break
            await asyncio.sleep(0.01)
        assert started.is_set()
        async with database.sessions.begin() as session:
            await session.execute(
                update(Job)
                .where(Job.id == old.id)
                .values(lease_expires_at=func.now() - timedelta(seconds=1))
            )
        replacement = await queue.claim("new")
        release.set()
        with pytest.raises(LostClaim):
            await task
        async with database.sessions() as session:
            assert await session.scalar(select(func.count()).select_from(DocumentChunk)) == 0
            assert await session.scalar(select(func.count()).select_from(EmbeddingCache)) == 0
        await execute(database, replacement, FakeEmbedder())
        async with database.sessions() as session:
            assert (await session.get(DocumentIndex, index.id)).status == "ready"
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)


async def test_timeout_does_not_publish_partial_index(database):
    import time

    database.settings = database.settings.model_copy(
        update={"document_index_timeout_seconds": 0.01}
    )
    doc = await extracted(database)
    index = await request_index(database, doc.project_id, doc.id)

    class Slow(FakeEmbedder):
        def prepare(self):
            time.sleep(0.1)
            return super().prepare()

    await process(database, index, Slow())
    async with database.sessions() as session:
        current = await session.get(DocumentIndex, index.id)
        assert current.status == "failed" and current.error_category == "index_timeout"
        assert await session.scalar(select(func.count()).select_from(DocumentChunk)) == 0


async def test_cache_model_scope_and_normalization_constraints(database):
    from decisionflow.knowledge.embedding_model import FINGERPRINT

    doc = await extracted(database)
    index = await request_index(database, doc.project_id, doc.id)
    async with database.sessions.begin() as session:
        cached = EmbeddingCache(
            project_id=doc.project_id,
            model_fingerprint="0" * 64,
            text_hash="a" * 64,
            embedding=[1.0] + [0.0] * 383,
        )
        session.add(cached)
        await session.flush()
        identity = cached.id
    async with database.sessions.begin() as session:
        session.add(
            DocumentChunk(
                project_id=doc.project_id,
                index_id=index.id,
                model_fingerprint=FINGERPRINT,
                embedding_id=identity,
                position=0,
                start_offset=0,
                end_offset=4,
                text="word",
                token_count=1,
            )
        )
        with pytest.raises(IntegrityError):
            await session.flush()
    async with database.sessions.begin() as session:
        session.add(
            EmbeddingCache(
                project_id=doc.project_id,
                model_fingerprint=FINGERPRINT,
                text_hash="b" * 64,
                embedding=[2.0] + [0.0] * 383,
            )
        )
        with pytest.raises(IntegrityError):
            await session.flush()


@pytest.mark.embeddings
async def test_real_minilm_vectors_round_trip_through_pgvector(database, request):
    from pathlib import Path

    from decisionflow.knowledge.embedding_model import LocalEmbedder

    doc = await extracted(
        database, data=("Versioned document snapshots retain exact evidence. " * 80).encode()
    )
    index = await request_index(database, doc.project_id, doc.id)
    backend = LocalEmbedder(Path(request.config.getoption("embedding_cache")))
    await process(database, index, backend)
    async with database.sessions() as session:
        current = await session.get(DocumentIndex, index.id)
        assert current.status == "ready"
        cached = await session.scalar(
            select(EmbeddingCache).where(EmbeddingCache.project_id == doc.project_id)
        )
        assert len(cached.embedding) == 384
        assert sum(abs(float(x)) > 1e-6 for x in cached.embedding) > 300
        assert abs(sum(float(x * x) for x in cached.embedding) - 1) < 1e-5
        piece = await session.scalar(
            select(DocumentChunk).where(DocumentChunk.embedding_id == cached.id)
        )
    repeated = backend.embed([piece.text])[0]
    async with database.sessions() as session:
        distance = await session.scalar(
            select(EmbeddingCache.embedding.cosine_distance(repeated)).where(
                EmbeddingCache.id == cached.id
            )
        )
        assert abs(distance) < 1e-5
