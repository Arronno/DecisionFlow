"""Exact scoped cosine retrieval with bounded candidates and deterministic deduplication."""

import asyncio
import hashlib
from typing import Any
from uuid import UUID

from pydantic import Field
from sqlalchemy import exists, func, select
from sqlalchemy.orm import aliased
from sqlalchemy.sql.elements import ColumnElement

from decisionflow.config import Settings
from decisionflow.domain.research import Contract
from decisionflow.knowledge.embedding_model import FINGERPRINT, LocalEmbedder, normalized_vector
from decisionflow.knowledge.errors import DocumentError
from decisionflow.knowledge.indexing import Embedder
from decisionflow.persistence.database import Database
from decisionflow.persistence.models import (
    Document,
    DocumentChunk,
    DocumentIndex,
    EmbeddingCache,
    Project,
)
from decisionflow.services.runs import ScopedNotFound


class RetrievalHit(Contract):
    document_id: UUID
    snapshot_id: UUID
    index_id: UUID
    chunk_id: UUID
    filename: str
    version: int
    position: int
    text: str = Field(min_length=1, max_length=12000)
    start: int = Field(ge=0)
    end: int = Field(gt=0)
    page: int | None
    heading: str | None
    score: float = Field(ge=-1, le=1, allow_inf_nan=False)


def deduplicate(hits: list[RetrievalHit], maximum: int) -> list[RetrievalHit]:
    selected: list[RetrievalHit] = []
    seen_text: set[tuple[UUID, str]] = set()
    for hit in hits:
        key = (hit.document_id, hashlib.sha256(hit.text.encode()).hexdigest())
        if key in seen_text:
            continue
        if any(
            hit.index_id == other.index_id
            and hit.page == other.page
            and hit.heading == other.heading
            and (
                abs(hit.position - other.position) <= 1
                or max(hit.start, other.start) < min(hit.end, other.end)
            )
            for other in selected
        ):
            continue
        selected.append(hit)
        seen_text.add(key)
        if len(selected) == maximum:
            break
    return selected


class RetrievalService:
    def __init__(
        self,
        database: Database,
        settings: Settings | None = None,
        embedder: Embedder | None = None,
        *,
        fingerprint: str = FINGERPRINT,
    ) -> None:
        self.database = database
        self.settings = settings or database.settings
        self.embedder = embedder or LocalEmbedder(
            self.settings.embedding_cache_directory, self.settings.embedding_threads
        )
        self.fingerprint = fingerprint

    async def search(
        self,
        project_id: UUID,
        query: str,
        *,
        document_ids: tuple[UUID, ...] = (),
        top_k: int | None = None,
    ) -> list[RetrievalHit]:
        query = query.strip()
        if not query or len(query) > 1000 or "\x00" in query:
            raise DocumentError("invalid_knowledge_query")
        if len(document_ids) > 16 or len(set(document_ids)) != len(document_ids):
            raise DocumentError("invalid_document_filter")
        if top_k is not None and not 1 <= top_k <= 12:
            raise DocumentError("invalid_retrieval_limit")
        maximum = min(top_k or self.settings.knowledge_top_k, self.settings.knowledge_top_k)
        try:
            async with asyncio.timeout(self.settings.knowledge_timeout_seconds):
                return await self._search(project_id, query, document_ids, maximum)
        except TimeoutError:
            raise DocumentError("knowledge_timeout", 503) from None
        except DocumentError as exc:
            if exc.category in (
                "embedding_cache_missing",
                "embedding_cache_corrupt",
                "invalid_embedding",
            ):
                raise DocumentError(exc.category, 503) from None
            raise

    async def _search(
        self, project_id: UUID, query: str, document_ids: tuple[UUID, ...], maximum: int
    ) -> list[RetrievalHit]:
        async with self.database.sessions() as session:
            if await session.get(Project, project_id) is None:
                raise ScopedNotFound
            if document_ids:
                found = (
                    await session.scalars(
                        select(Document.id).where(
                            Document.id.in_(document_ids), Document.project_id == project_id
                        )
                    )
                ).all()
                if set(found) != set(document_ids):
                    raise ScopedNotFound
            # One ready current-model index per document. A new failed/unfinished
            # revision suppresses default use of its predecessor; explicit IDs opt in.
            child = aliased(Document)
            condition: Any = (
                Document.id.in_(document_ids)
                if document_ids
                else ~exists(
                    select(child.id).where(
                        child.previous_document_id == Document.id, child.project_id == project_id
                    )
                )
            )
            ranked = (
                select(
                    DocumentIndex.id.label("identity"),
                    func.row_number()
                    .over(
                        partition_by=DocumentIndex.document_id,
                        order_by=(DocumentIndex.completed_at.desc(), DocumentIndex.id.desc()),
                    )
                    .label("rank"),
                )
                .join(Document, Document.id == DocumentIndex.document_id)
                .where(
                    DocumentIndex.project_id == project_id,
                    Document.project_id == project_id,
                    Document.status == "extracted",
                    DocumentIndex.status == "ready",
                    DocumentIndex.model_fingerprint == self.fingerprint,
                    condition,
                )
                .subquery()
            )
            eligible = select(ranked.c.identity).where(ranked.c.rank == 1)
            has_data = await session.scalar(
                select(DocumentChunk.id)
                .where(DocumentChunk.project_id == project_id, DocumentChunk.index_id.in_(eligible))
                .limit(1)
            )
        if has_data is None:
            return []
        if self.fingerprint != FINGERPRINT:
            raise DocumentError("embedding_model_changed", 503)
        values = await asyncio.to_thread(self.embedder.embed, [query])
        if len(values) != 1:
            raise DocumentError("invalid_embedding", 503)
        vector = normalized_vector(values[0])
        distance: ColumnElement[float] = EmbeddingCache.embedding.cosine_distance(vector)
        async with self.database.sessions() as session:
            rows = await session.execute(
                select(DocumentChunk, DocumentIndex, Document, distance)
                .join(DocumentIndex, DocumentChunk.index_id == DocumentIndex.id)
                .join(Document, DocumentIndex.document_id == Document.id)
                .join(EmbeddingCache, DocumentChunk.embedding_id == EmbeddingCache.id)
                .where(
                    DocumentChunk.index_id.in_(eligible),
                    DocumentChunk.project_id == project_id,
                    DocumentIndex.project_id == project_id,
                    Document.project_id == project_id,
                    EmbeddingCache.project_id == project_id,
                    DocumentChunk.model_fingerprint == self.fingerprint,
                    EmbeddingCache.model_fingerprint == self.fingerprint,
                    distance <= 1 - self.settings.knowledge_min_score,
                )
                .order_by(distance, Document.id, DocumentChunk.position)
                .limit(self.settings.knowledge_candidate_limit)
            )
            hits = [
                RetrievalHit(
                    document_id=doc.id,
                    snapshot_id=index.snapshot_id,
                    index_id=index.id,
                    chunk_id=chunk.id,
                    filename=doc.filename,
                    version=doc.version,
                    position=chunk.position,
                    text=chunk.text,
                    start=chunk.start_offset,
                    end=chunk.end_offset,
                    page=chunk.page,
                    heading=chunk.heading,
                    score=max(-1, min(1, 1 - float(score))),
                )
                for chunk, index, doc, score in rows.all()
            ]
        return deduplicate(hits, maximum)
