"""Lease-fenced extraction and immutable snapshot commits for uploaded documents."""

from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from decisionflow.knowledge.extraction import extract
from decisionflow.knowledge.staging import DocumentError, staged_path
from decisionflow.llm.gate import LostClaim
from decisionflow.persistence.database import Database
from decisionflow.persistence.models import Document, DocumentSnapshot, Job
from decisionflow.persistence.queue import Claim


async def owned_document(
    session: AsyncSession, claim: Claim, *, kind: str = "ingestion"
) -> tuple[Document, datetime]:
    job = await session.scalar(
        select(Job)
        .where(
            Job.id == claim.id,
            Job.project_id == claim.project_id,
            Job.kind == kind,
            Job.status == "running",
            Job.lease_token == claim.token,
            Job.lease_owner == claim.owner,
        )
        .with_for_update()
    )
    now = await session.scalar(select(func.clock_timestamp()))
    assert now is not None
    if (
        job is None
        or job.lease_expires_at is None
        or job.lease_expires_at <= now
        or job.document_id is None
    ):
        raise LostClaim
    document = await session.scalar(
        select(Document)
        .where(
            Document.id == job.document_id,
            Document.project_id == claim.project_id,
        )
        .with_for_update()
    )
    if document is None:
        raise LostClaim
    return document, now


async def execute(database: Database, claim: Claim) -> None:
    async with database.sessions.begin() as session:
        document, _ = await owned_document(session, claim)
        if document.status not in ("queued", "staged"):
            return
        identity, media = document.id, document.media_type
        expected = document.size_bytes, document.content_hash
    category = None
    result = None
    try:
        result = await extract(
            database.settings,
            staged_path(database.settings.upload_directory.resolve(), identity),
            media,
            expected[0],
            expected[1],
        )
    except DocumentError as exc:
        category = exc.category
    async with database.sessions.begin() as session:
        document, now = await owned_document(session, claim)
        if document.status in ("queued", "staged"):
            if result is not None:
                session.add(
                    DocumentSnapshot(
                        document_id=identity,
                        project_id=document.project_id,
                        extractor_version=result.extractor_version,
                        text=result.text,
                        text_hash=result.text_hash,
                        segments=[s.model_dump() for s in result.segments],
                        page_count=result.page_count,
                    )
                )
            document.status = "failed" if category else "extracted"
            document.error_category = category
            document.validated_at = now if category is None else None
