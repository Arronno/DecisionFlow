"""Durable index requests and lease-fenced atomic chunk/vector persistence."""

import asyncio
import hashlib
from typing import Protocol
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from tokenizers import Tokenizer

from decisionflow.knowledge.chunking import chunks
from decisionflow.knowledge.embedding_model import (
    DIMENSIONS,
    FINGERPRINT,
    MODEL,
    REVISION,
    LocalEmbedder,
    normalized_vector,
)
from decisionflow.knowledge.errors import DocumentError
from decisionflow.knowledge.extraction_contracts import ExtractedText
from decisionflow.knowledge.worker import owned_document
from decisionflow.persistence.database import Database
from decisionflow.persistence.models import (
    Document,
    DocumentChunk,
    DocumentIndex,
    DocumentSnapshot,
    EmbeddingCache,
    Job,
    Project,
)
from decisionflow.persistence.queue import Claim
from decisionflow.services.runs import ScopedNotFound


class Embedder(Protocol):
    def prepare(self) -> Tokenizer: ...
    def embed(self, texts: list[str]) -> list[list[float]]: ...


async def request_index(database: Database, project_id: UUID, document_id: UUID) -> DocumentIndex:
    settings = database.settings
    async with database.sessions.begin() as session:
        if (
            await session.scalar(select(Project).where(Project.id == project_id).with_for_update())
            is None
        ):
            raise ScopedNotFound
        await session.execute(
            select(Job)
            .where(Job.document_id == document_id, Job.project_id == project_id)
            .order_by(Job.id)
            .with_for_update()
        )
        document = await session.scalar(
            select(Document)
            .where(Document.id == document_id, Document.project_id == project_id)
            .with_for_update()
        )
        if document is None:
            raise ScopedNotFound
        if document.status != "extracted":
            raise DocumentError("document_not_extracted", 409)
        snapshot = await session.scalar(
            select(DocumentSnapshot).where(
                DocumentSnapshot.document_id == document_id,
                DocumentSnapshot.project_id == project_id,
            )
        )
        if snapshot is None:
            raise DocumentError("document_not_extracted", 409)
        index = await session.scalar(
            select(DocumentIndex)
            .where(
                DocumentIndex.project_id == project_id,
                DocumentIndex.snapshot_id == snapshot.id,
                DocumentIndex.model_fingerprint == FINGERPRINT,
                DocumentIndex.chunk_tokens == settings.document_chunk_tokens,
                DocumentIndex.chunk_overlap == settings.document_chunk_overlap,
                DocumentIndex.chunk_algorithm == "wp-offset-v1",
            )
            .with_for_update()
        )
        if index is not None:
            if index.status != "failed":
                return index
            if index.retry_count >= 2:
                raise DocumentError("index_retries_exhausted", 409)
            index.retry_count += 1
            index.status, index.error_category = "queued", None
        else:
            index = DocumentIndex(
                id=uuid4(),
                project_id=project_id,
                document_id=document_id,
                snapshot_id=snapshot.id,
                model_fingerprint=FINGERPRINT,
                model_name=MODEL,
                model_revision=REVISION,
                dimensions=DIMENSIONS,
                chunk_tokens=settings.document_chunk_tokens,
                chunk_overlap=settings.document_chunk_overlap,
                config={
                    "batch_size": settings.embedding_batch_size,
                    "max_chunks": settings.document_max_chunks,
                    "timeout": settings.document_index_timeout_seconds,
                },
            )
            session.add(index)
            await session.flush()
        session.add(
            Job(
                project_id=project_id,
                document_id=document_id,
                index_id=index.id,
                kind="indexing",
                dedup_key=f"index:{index.id}:{index.retry_count}",
            )
        )
        return index


async def execute(database: Database, claim: Claim, embedder: Embedder | None = None) -> None:
    async with database.sessions.begin() as session:
        document, _ = await owned_document(session, claim, kind="indexing")
        job = await session.get(Job, claim.id)
        assert job is not None
        index = await session.get(DocumentIndex, job.index_id)
        if index is None or index.status != "queued":
            return
        snapshot = await session.get(DocumentSnapshot, index.snapshot_id)
        assert snapshot is not None
        identity, config = index.id, dict(index.config)
        fingerprint, target, overlap = (
            index.model_fingerprint,
            index.chunk_tokens,
            index.chunk_overlap,
        )
        snapshot_data = ExtractedText(
            extractor_version=snapshot.extractor_version,
            text=snapshot.text,
            text_hash=snapshot.text_hash,
            segments=snapshot.segments,
            page_count=snapshot.page_count,
        )
    provider = embedder or LocalEmbedder(
        database.settings.embedding_cache_directory, database.settings.embedding_threads
    )

    async def guard() -> None:
        async with database.sessions.begin() as session:
            await owned_document(session, claim, kind="indexing")

    category = None
    try:
        if fingerprint != FINGERPRINT:
            raise DocumentError("embedding_model_changed")
        async with asyncio.timeout(config["timeout"]):
            tokenizer = await asyncio.to_thread(provider.prepare)
            pieces = await asyncio.to_thread(
                chunks, snapshot_data, tokenizer, target, overlap, config["max_chunks"]
            )
            hashes = {
                hashlib.sha256(piece.text.encode()).hexdigest(): piece.text for piece in pieces
            }
            async with database.sessions() as session:
                existing = (
                    await session.scalars(
                        select(EmbeddingCache).where(
                            EmbeddingCache.project_id == claim.project_id,
                            EmbeddingCache.model_fingerprint == fingerprint,
                            EmbeddingCache.text_hash.in_(hashes),
                        )
                    )
                ).all()
            known = {item.text_hash: item.id for item in existing}
            missing = [key for key in hashes if key not in known]
            vectors: dict[str, list[float]] = {}
            for offset in range(0, len(missing), config["batch_size"]):
                await guard()
                batch = missing[offset : offset + config["batch_size"]]
                output = await asyncio.to_thread(provider.embed, [hashes[key] for key in batch])
                if len(output) != len(batch):
                    raise DocumentError("invalid_embedding")
                for key, value in zip(batch, output, strict=True):
                    vectors[key] = normalized_vector(value)
                await guard()
            async with database.sessions.begin() as session:
                _, now = await owned_document(session, claim, kind="indexing")
                current = await session.get(DocumentIndex, identity, with_for_update=True)
                assert current is not None
                if current.status != "queued":
                    return
                for key in sorted(vectors):
                    vector = vectors[key]
                    await session.execute(
                        insert(EmbeddingCache)
                        .values(
                            id=uuid4(),
                            project_id=claim.project_id,
                            model_fingerprint=fingerprint,
                            text_hash=key,
                            embedding=vector,
                        )
                        .on_conflict_do_nothing(constraint="embedding_replay")
                    )
                cached = (
                    await session.scalars(
                        select(EmbeddingCache).where(
                            EmbeddingCache.project_id == claim.project_id,
                            EmbeddingCache.model_fingerprint == fingerprint,
                            EmbeddingCache.text_hash.in_(hashes),
                        )
                    )
                ).all()
                ids = {item.text_hash: item.id for item in cached}
                for position, piece in enumerate(pieces):
                    session.add(
                        DocumentChunk(
                            project_id=claim.project_id,
                            index_id=identity,
                            model_fingerprint=fingerprint,
                            embedding_id=ids[hashlib.sha256(piece.text.encode()).hexdigest()],
                            position=position,
                            start_offset=piece.start,
                            end_offset=piece.end,
                            text=piece.text,
                            token_count=piece.tokens,
                            page=piece.page,
                            heading=piece.heading,
                        )
                    )
                current.status, current.completed_at = "ready", now
    except TimeoutError:
        category = "index_timeout"
    except DocumentError as exc:
        category = exc.category
    if category is not None:
        async with database.sessions.begin() as session:
            await owned_document(session, claim, kind="indexing")
            current = await session.get(DocumentIndex, identity, with_for_update=True)
            assert current is not None
            if current.status == "queued":
                current.status, current.error_category = "failed", category
