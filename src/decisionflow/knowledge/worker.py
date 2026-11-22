"""Lease-fenced staged-file verification; semantic ingestion arrives next stage."""

import asyncio
import errno
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from decisionflow.knowledge.staging import DocumentError, staged_path, validate_file
from decisionflow.llm.gate import LostClaim
from decisionflow.persistence.database import Database
from decisionflow.persistence.models import Document, Job
from decisionflow.persistence.queue import Claim


async def owned_document(session: AsyncSession, claim: Claim) -> tuple[Document, datetime]:
    job = await session.scalar(
        select(Job)
        .where(
            Job.id == claim.id,
            Job.project_id == claim.project_id,
            Job.kind == "ingestion",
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
        if document.status != "queued":
            return
        identity, filename, media = document.id, document.filename, document.media_type
        expected = document.size_bytes, document.content_hash
    category = None
    try:
        actual = await asyncio.to_thread(
            validate_file,
            staged_path(database.settings.upload_directory.resolve(), identity),
            filename,
            media,
            database.settings.document_max_bytes,
        )
        if actual != expected:
            category = "staged_content_changed"
    except FileNotFoundError:
        category = "staged_file_missing"
    except DocumentError as exc:
        category = exc.category
    except OSError as exc:
        if exc.errno not in (errno.ELOOP, errno.EISDIR):
            raise
        category = "invalid_staged_file"
    async with database.sessions.begin() as session:
        document, now = await owned_document(session, claim)
        if document.status == "queued":
            document.status = "failed" if category else "staged"
            document.error_category = category
            document.validated_at = now if category is None else None
