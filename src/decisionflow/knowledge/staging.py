"""Bounded local document staging. No extraction, execution or model calls."""

import asyncio
import codecs
import hashlib
import os
import re
from collections.abc import AsyncIterable
from pathlib import Path, PurePosixPath, PureWindowsPath
from uuid import UUID, uuid4

from sqlalchemy import select

from decisionflow.knowledge.errors import DocumentError as DocumentError
from decisionflow.persistence.database import Database
from decisionflow.persistence.models import Document, Job, Project
from decisionflow.services.runs import ScopedNotFound

TYPES = {".txt": "text/plain", ".md": "text/markdown", ".pdf": "application/pdf"}


def validate_name(filename: str, media_type: str) -> None:
    if (
        not 1 <= len(filename) <= 200
        or filename in (".", "..")
        or any(ord(char) < 32 or ord(char) == 127 for char in filename)
        or PurePosixPath(filename).name != filename
        or PureWindowsPath(filename).name != filename
        or ":" in filename
    ):
        raise DocumentError("invalid_filename")
    if TYPES.get(Path(filename).suffix.lower()) != media_type:
        raise DocumentError("unsupported_document_type", 415)


def staged_path(root: Path, identity: UUID) -> Path:
    return root / f"{identity}.upload"


def validate_file(path: Path, filename: str, media_type: str, limit: int) -> tuple[int, str]:
    validate_name(filename, media_type)
    total, digest = 0, hashlib.sha256()
    decoder = codecs.getincrementaldecoder("utf-8-sig")()
    prefix = b""
    # Never follow a replaced staged-file symlink, even inside a trusted mount.
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    import stat

    with os.fdopen(descriptor, "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise DocumentError("invalid_staged_file")
        while block := stream.read(65536):
            total += len(block)
            if total > limit:
                raise DocumentError("document_too_large", 413)
            digest.update(block)
            prefix = (prefix + block)[:8]
            if media_type != "application/pdf":
                try:
                    text = decoder.decode(block)
                except UnicodeError:
                    raise DocumentError("invalid_utf8") from None
                if "\x00" in text:
                    raise DocumentError("binary_text_document")
        if media_type == "application/pdf":
            if not prefix.startswith(b"%PDF-"):
                raise DocumentError("invalid_pdf_signature")
        else:
            try:
                decoder.decode(b"", final=True)
            except UnicodeError:
                raise DocumentError("invalid_utf8") from None
            if prefix.startswith((b"%PDF-", b"PK\x03\x04", b"\x89PNG")):
                raise DocumentError("binary_text_document")
    if total == 0:
        raise DocumentError("empty_document")
    return total, digest.hexdigest()


async def submit(
    database: Database,
    project_id: UUID,
    filename: str,
    media_type: str,
    key: str,
    body: AsyncIterable[bytes],
    previous_document_id: UUID | None = None,
) -> Document:
    validate_name(filename, media_type)
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,120}", key):
        raise DocumentError("invalid_idempotency_key")
    async with database.sessions() as session:
        if await session.get(Project, project_id) is None:
            raise ScopedNotFound
    settings = database.settings
    root = settings.upload_directory.resolve()
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    identity = uuid4()
    temporary = root / f"{identity}.part"
    final = staged_path(root, identity)
    try:
        async with asyncio.timeout(settings.document_upload_timeout_seconds):
            size = 0
            descriptor = os.open(
                temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600
            )
            with os.fdopen(descriptor, "wb") as stream:
                async for block in body:
                    size += len(block)
                    if size > settings.document_max_bytes:
                        raise DocumentError("document_too_large", 413)
                    await asyncio.to_thread(stream.write, block)
                await asyncio.to_thread(stream.flush)
                await asyncio.to_thread(os.fsync, stream.fileno())
            actual_size, digest = await asyncio.to_thread(
                validate_file, temporary, filename, media_type, settings.document_max_bytes
            )
            async with database.sessions.begin() as session:
                if (
                    await session.scalar(
                        select(Project).where(Project.id == project_id).with_for_update()
                    )
                    is None
                ):
                    raise ScopedNotFound
                existing = await session.scalar(
                    select(Document).where(
                        Document.project_id == project_id, Document.idempotency_key == key
                    )
                )
                if existing is not None:
                    if (
                        existing.filename,
                        existing.media_type,
                        existing.content_hash,
                        existing.previous_document_id,
                    ) != (
                        filename,
                        media_type,
                        digest,
                        previous_document_id,
                    ):
                        raise DocumentError("idempotency_conflict", 409)
                    return existing
                version = 1
                if previous_document_id is not None:
                    previous = await session.scalar(
                        select(Document).where(
                            Document.id == previous_document_id, Document.project_id == project_id
                        )
                    )
                    if previous is None:
                        raise ScopedNotFound
                    if (previous.filename, previous.media_type) != (filename, media_type):
                        raise DocumentError("version_identity_mismatch", 409)
                    if (
                        await session.scalar(
                            select(Document.id).where(
                                Document.previous_document_id == previous_document_id
                            )
                        )
                        is not None
                    ):
                        raise DocumentError("version_already_superseded", 409)
                    version = previous.version + 1
                os.replace(temporary, final)
                # Persist directory metadata before the database refers to the file.
                descriptor = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    await asyncio.to_thread(os.fsync, descriptor)
                finally:
                    os.close(descriptor)
                document = Document(
                    id=identity,
                    project_id=project_id,
                    filename=filename,
                    media_type=media_type,
                    content_hash=digest,
                    size_bytes=actual_size,
                    idempotency_key=key,
                    previous_document_id=previous_document_id,
                    version=version,
                )
                session.add(document)
                await session.flush()
                session.add(
                    Job(
                        project_id=project_id,
                        document_id=identity,
                        kind="ingestion",
                        dedup_key=f"document:{identity}",
                    )
                )
                return document
    except TimeoutError:
        raise DocumentError("upload_timeout", 408) from None
    finally:
        temporary.unlink(missing_ok=True)


async def request_extraction(database: Database, project_id: UUID, document_id: UUID) -> Document:
    """Queue one extraction for a Stage 1 staged document; replay is idempotent."""
    async with database.sessions.begin() as session:
        if (
            await session.scalar(select(Project).where(Project.id == project_id).with_for_update())
            is None
        ):
            raise ScopedNotFound
        # Match worker lock order: jobs before document.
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
        if document.status in ("queued", "extracted"):
            return document
        if document.status != "staged":
            raise DocumentError("document_cannot_extract", 409)
        document.status = "queued"
        session.add(
            Job(
                project_id=project_id,
                document_id=document_id,
                kind="ingestion",
                dedup_key=f"extract:{document_id}",
            )
        )
        return document
