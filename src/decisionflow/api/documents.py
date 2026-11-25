"""Bounded raw-body document uploads and project-scoped staging status."""

from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select

from decisionflow.api.projects import database_for
from decisionflow.api.runs import Key
from decisionflow.knowledge.embedding_model import FINGERPRINT
from decisionflow.knowledge.extraction_contracts import ExtractedText
from decisionflow.knowledge.staging import DocumentError, request_extraction, submit
from decisionflow.persistence.models import Document, DocumentIndex, DocumentSnapshot, Job
from decisionflow.services.runs import ScopedNotFound

router = APIRouter(prefix="/api/v1/projects/{project_id}/documents", tags=["documents"])


class DocumentOutput(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    project_id: UUID
    filename: str
    media_type: str
    content_hash: str
    size_bytes: int
    status: str
    error_category: str | None
    created_at: datetime
    version: int
    previous_document_id: UUID | None
    validated_at: datetime | None


@router.post(
    "",
    status_code=202,
    response_model=DocumentOutput,
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                kind: {"schema": {"type": "string", "format": "binary"}}
                for kind in ("text/plain", "text/markdown", "application/pdf")
            },
        }
    },
)
async def upload(
    project_id: UUID,
    filename: str,
    request: Request,
    key: Key,
    previous_document_id: UUID | None = None,
) -> DocumentOutput:
    media = request.headers.get("content-type", "").lower()
    if ";" in media and media.split(";", 1)[1].replace(" ", "") not in (
        "charset=utf-8",
        'charset="utf-8"',
    ):
        raise HTTPException(415, "Only UTF-8 text is supported")
    media = media.split(";", 1)[0].strip()
    database = database_for(request)
    length = request.headers.get("content-length")
    if length is not None:
        try:
            size = int(length)
        except ValueError:
            raise HTTPException(400, "Invalid Content-Length") from None
        if size < 0:
            raise HTTPException(400, "Invalid Content-Length")
        if size > database.settings.document_max_bytes:
            raise HTTPException(413, "document_too_large")
    try:
        document = await submit(
            database, project_id, filename, media, key, request.stream(), previous_document_id
        )
    except ScopedNotFound:
        raise HTTPException(404, "Project not found") from None
    except DocumentError as exc:
        raise HTTPException(exc.status, exc.category) from None
    return DocumentOutput.model_validate(document)


@router.get("/{document_id}")
async def status(project_id: UUID, document_id: UUID, request: Request) -> dict[str, object]:
    async with database_for(request).sessions() as session:
        document = await session.scalar(
            select(Document).where(Document.id == document_id, Document.project_id == project_id)
        )
        if document is None:
            raise HTTPException(404, "Document not found")
        job = await session.scalar(
            select(Job)
            .where(Job.document_id == document_id, Job.project_id == project_id)
            .order_by(Job.created_at.desc())
            .limit(1)
        )
        compatible = await session.scalar(
            select(DocumentIndex.id)
            .where(
                DocumentIndex.document_id == document_id,
                DocumentIndex.project_id == project_id,
                DocumentIndex.status == "ready",
                DocumentIndex.model_fingerprint == FINGERPRINT,
            )
            .limit(1)
        )
        successor = await session.scalar(
            select(Document.id)
            .where(Document.previous_document_id == document_id, Document.project_id == project_id)
            .limit(1)
        )
        searchable = compatible is not None and document.status == "extracted"
        return {
            **DocumentOutput.model_validate(document).model_dump(mode="json"),
            "searchable": searchable,
            "default_searchable": searchable and successor is None,
            "job": {"status": job.status, "attempts": job.attempts, "last_error": job.last_error}
            if job
            else None,
        }


@router.post("/{document_id}/extract", status_code=202, response_model=DocumentOutput)
async def extract_document(project_id: UUID, document_id: UUID, request: Request) -> DocumentOutput:
    try:
        document = await request_extraction(database_for(request), project_id, document_id)
    except ScopedNotFound:
        raise HTTPException(404, "Document not found") from None
    except DocumentError as exc:
        raise HTTPException(exc.status, exc.category) from None
    return DocumentOutput.model_validate(document)


@router.get("/{document_id}/text", response_model=ExtractedText)
async def extracted_text(project_id: UUID, document_id: UUID, request: Request) -> ExtractedText:
    async with database_for(request).sessions() as session:
        document = await session.scalar(
            select(Document).where(Document.id == document_id, Document.project_id == project_id)
        )
        if document is None:
            raise HTTPException(404, "Document not found")
        snapshot = await session.scalar(
            select(DocumentSnapshot).where(
                DocumentSnapshot.document_id == document_id,
                DocumentSnapshot.project_id == project_id,
            )
        )
        if snapshot is None:
            raise HTTPException(409, "Document text is not ready")
        return ExtractedText(
            extractor_version=snapshot.extractor_version,
            text=snapshot.text,
            text_hash=snapshot.text_hash,
            segments=snapshot.segments,
            page_count=snapshot.page_count,
        )


@router.post("/{document_id}/indexes", status_code=202)
async def index_document(
    project_id: UUID, document_id: UUID, request: Request
) -> dict[str, object]:
    from decisionflow.knowledge.indexing import request_index

    try:
        index = await request_index(database_for(request), project_id, document_id)
    except ScopedNotFound:
        raise HTTPException(404, "Document not found") from None
    except DocumentError as exc:
        raise HTTPException(exc.status, exc.category) from None
    return {
        "id": str(index.id),
        "status": index.status,
        "model_fingerprint": index.model_fingerprint,
        "searchable": False,
    }


@router.get("/{document_id}/indexes/{index_id}")
async def index_status(
    project_id: UUID,
    document_id: UUID,
    index_id: UUID,
    request: Request,
    offset: int = 0,
    limit: int = 50,
) -> dict[str, object]:
    from decisionflow.persistence.models import DocumentChunk, DocumentIndex

    if offset < 0 or not 1 <= limit <= 100:
        raise HTTPException(422, "Invalid chunk page")
    async with database_for(request).sessions() as session:
        index = await session.scalar(
            select(DocumentIndex).where(
                DocumentIndex.id == index_id,
                DocumentIndex.document_id == document_id,
                DocumentIndex.project_id == project_id,
            )
        )
        if index is None:
            raise HTTPException(404, "Document index not found")
        rows = (
            await session.scalars(
                select(DocumentChunk)
                .where(DocumentChunk.index_id == index_id, DocumentChunk.project_id == project_id)
                .order_by(DocumentChunk.position)
                .offset(offset)
                .limit(limit)
            )
        ).all()
        selected = await session.scalar(
            select(DocumentIndex.id)
            .where(
                DocumentIndex.document_id == document_id,
                DocumentIndex.project_id == project_id,
                DocumentIndex.status == "ready",
                DocumentIndex.model_fingerprint == FINGERPRINT,
            )
            .order_by(DocumentIndex.completed_at.desc(), DocumentIndex.id.desc())
            .limit(1)
        )
        return {
            "id": str(index.id),
            "status": index.status,
            "error_category": index.error_category,
            "model": index.model_name,
            "revision": index.model_revision,
            "model_fingerprint": index.model_fingerprint,
            "dimensions": index.dimensions,
            "chunk_tokens": index.chunk_tokens,
            "chunk_overlap": index.chunk_overlap,
            "retry_count": index.retry_count,
            "searchable": index.status == "ready" and selected == index.id,
            "chunks": [
                {
                    "position": c.position,
                    "start": c.start_offset,
                    "end": c.end_offset,
                    "text": c.text,
                    "token_count": c.token_count,
                    "page": c.page,
                    "heading": c.heading,
                }
                for c in rows
            ],
        }
