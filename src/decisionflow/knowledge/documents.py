"""Project-scoped reads of immutable document snapshots."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from decisionflow.knowledge.errors import DocumentError
from decisionflow.persistence.models import Document, DocumentSnapshot
from decisionflow.services.runs import ScopedNotFound


async def load_snapshot(
    session: AsyncSession, project_id: UUID, document_id: UUID
) -> tuple[Document, DocumentSnapshot]:
    row = (
        await session.execute(
            select(Document, DocumentSnapshot)
            .outerjoin(
                DocumentSnapshot,
                (DocumentSnapshot.document_id == Document.id)
                & (DocumentSnapshot.project_id == Document.project_id),
            )
            .where(Document.id == document_id, Document.project_id == project_id)
        )
    ).one_or_none()
    if row is None:
        raise ScopedNotFound
    document, snapshot = row
    if snapshot is None:
        raise DocumentError("document_text_not_ready", 409)
    return document, snapshot
