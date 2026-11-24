"""Short PostgreSQL transactions, expiring leases, and claim-token fencing."""

from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID, uuid4

from sqlalchemy import and_, func, or_, select, true, update
from sqlalchemy.dialects.postgresql import insert

from decisionflow.persistence.database import Database
from decisionflow.persistence.models import Document, DocumentIndex, Job, Run


class DeduplicationConflict(ValueError):
    """An existing key describes a different operation."""


@dataclass(frozen=True)
class Claim:
    id: UUID
    project_id: UUID
    kind: str
    token: UUID
    owner: str
    attempt: int


class Queue:
    def __init__(self, database: Database) -> None:
        self.database = database

    async def enqueue(
        self,
        project_id: UUID,
        key: str,
        kind: str = "diagnostic",
        run_id: UUID | None = None,
        max_attempts: int = 3,
    ) -> UUID:
        if not 1 <= len(key) <= 200 or not key.strip():
            raise ValueError("Deduplication key must contain 1-200 characters")
        if not 1 <= max_attempts <= 10:
            raise ValueError("max_attempts must be between 1 and 10")
        async with self.database.sessions.begin() as session:
            new_id = uuid4()
            await session.execute(
                insert(Job)
                .values(
                    id=new_id,
                    project_id=project_id,
                    kind=kind,
                    dedup_key=key,
                    run_id=run_id,
                    max_attempts=max_attempts,
                )
                .on_conflict_do_nothing(constraint="job_dedup")
            )
            job = (
                await session.scalars(
                    select(Job).where(Job.project_id == project_id, Job.dedup_key == key)
                )
            ).one()
            if (job.kind, job.run_id, job.max_attempts) != (kind, run_id, max_attempts):
                raise DeduplicationConflict("Deduplication key already describes another job")
            return job.id

    async def claim(self, owner: str, job_id: UUID | None = None) -> Claim | None:
        if not 1 <= len(owner) <= 100:
            raise ValueError("Worker identity must contain 1-100 characters")
        async with self.database.sessions.begin() as session:
            # Reap at most 100 exhausted claims per poll, with locks held only here.
            for _ in range(100):
                job = (
                    await session.scalars(
                        select(Job)
                        .where(
                            or_(
                                and_(
                                    Job.status == "queued",
                                    Job.available_at <= func.clock_timestamp(),
                                ),
                                and_(
                                    Job.status == "running",
                                    Job.lease_expires_at <= func.clock_timestamp(),
                                ),
                            )
                        )
                        .where(Job.id == job_id if job_id is not None else true())
                        .order_by(Job.available_at, Job.id)
                        .limit(1)
                        .with_for_update(skip_locked=True)
                    )
                ).first()
                if job is None:
                    return None
                if job.attempts >= job.max_attempts:
                    job.status = "failed"
                    job.last_error = "attempts_exhausted"
                    job.lease_owner = job.lease_token = job.lease_expires_at = None
                    if job.run_id is not None:
                        await session.execute(
                            update(Run)
                            .where(Run.id == job.run_id, Run.status.in_(("queued", "running")))
                            .values(status="failed")
                        )
                    if job.document_id is not None:
                        await session.execute(
                            update(Document)
                            .where(
                                Document.id == job.document_id,
                                Document.project_id == job.project_id,
                                Document.status == "queued",
                            )
                            .values(status="failed", error_category="attempts_exhausted")
                        )
                    if job.index_id is not None:
                        await session.execute(
                            update(DocumentIndex)
                            .where(
                                DocumentIndex.id == job.index_id,
                                DocumentIndex.project_id == job.project_id,
                                DocumentIndex.status == "queued",
                            )
                            .values(status="failed", error_category="attempts_exhausted")
                        )
                    await session.flush()
                    continue
                now = await session.scalar(select(func.clock_timestamp()))
                assert now is not None
                job.status = "running"
                job.attempts += 1
                job.lease_owner = owner
                job.lease_token = uuid4()
                job.lease_expires_at = now + timedelta(
                    seconds=self.database.settings.worker_lease_seconds
                )
                return Claim(job.id, job.project_id, job.kind, job.lease_token, owner, job.attempts)
        return None

    async def heartbeat(self, claim: Claim) -> bool:
        async with self.database.sessions.begin() as session:
            job = (
                await session.scalars(
                    select(Job)
                    .where(
                        Job.id == claim.id,
                        Job.status == "running",
                        Job.lease_token == claim.token,
                        Job.lease_owner == claim.owner,
                    )
                    .with_for_update()
                )
            ).first()
            now = await session.scalar(select(func.clock_timestamp()))
            assert now is not None
            if job is None or job.lease_expires_at is None or job.lease_expires_at <= now:
                return False
            job.lease_expires_at = now + timedelta(
                seconds=self.database.settings.worker_lease_seconds
            )
            return True

    async def finish(self, claim: Claim, error: str | None = None, delay_seconds: int = 0) -> bool:
        if delay_seconds < 0 or delay_seconds > 3600:
            raise ValueError("Retry delay must be between 0 and 3600 seconds")
        async with self.database.sessions.begin() as session:
            job = (
                await session.scalars(
                    select(Job)
                    .where(
                        Job.id == claim.id,
                        Job.status == "running",
                        Job.lease_token == claim.token,
                        Job.lease_owner == claim.owner,
                        Job.lease_expires_at > func.clock_timestamp(),
                    )
                    .with_for_update(skip_locked=True)
                )
            ).first()
            now = await session.scalar(select(func.clock_timestamp()))
            assert now is not None
            if job is None or job.lease_expires_at is None or job.lease_expires_at <= now:
                return False
            # Clear lease fields before any query can autoflush a terminal status.
            job.lease_owner = job.lease_token = job.lease_expires_at = None
            if error is None:
                job.status = "succeeded"
            else:
                job.status = "failed" if job.attempts >= job.max_attempts else "queued"
                # Store controlled categories, never raw exception text.
                job.last_error = (
                    error
                    if error in ("unsupported_job", "handler_failed", "interrupted")
                    else "handler_failed"
                )
                job.available_at = func.clock_timestamp() + timedelta(seconds=delay_seconds)
                if job.status == "failed" and job.run_id is not None:
                    await session.execute(
                        update(Run)
                        .where(Run.id == job.run_id, Run.status.in_(("queued", "running")))
                        .values(status="failed")
                    )
            if error is not None and job.status == "failed" and job.document_id is not None:
                await session.execute(
                    update(Document)
                    .where(
                        Document.id == job.document_id,
                        Document.project_id == job.project_id,
                        Document.status == "queued",
                    )
                    .values(status="failed", error_category="attempts_exhausted")
                )
            if error is not None and job.status == "failed" and job.index_id is not None:
                await session.execute(
                    update(DocumentIndex)
                    .where(
                        DocumentIndex.id == job.index_id,
                        DocumentIndex.project_id == job.project_id,
                        DocumentIndex.status == "queued",
                    )
                    .values(status="failed", error_category="attempts_exhausted")
                )
            return True
