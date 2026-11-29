"""Revision-bound, durable operator review requests."""

import re
from typing import Literal, Self
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import select

from decisionflow.persistence.database import Database
from decisionflow.persistence.models import Job, ReportReview, ReportRevision, Run
from decisionflow.services.runs import RunConflict, ScopedNotFound, event

REPORT_REVISION = 1


class ReviewInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    revision: int = Field(ge=1, strict=True)
    decision: Literal["approve", "reject", "revise"]
    feedback: str = Field(default="", max_length=1000)

    @field_validator("feedback")
    @classmethod
    def no_nul(cls, value: str) -> str:
        if "\x00" in value:
            raise ValueError("NUL characters are unsupported")
        return value

    @model_validator(mode="after")
    def revision_feedback(self) -> Self:
        if self.decision == "revise" and not self.feedback:
            raise ValueError("Revision requests require feedback")
        return self


def current_revision(run: Run) -> int:
    return int(run.result.get("report_revision", REPORT_REVISION))


async def submit(
    database: Database, project_id: UUID, run_id: UUID, key: str, payload: ReviewInput
) -> ReportReview:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,120}", key):
        raise RunConflict("Invalid idempotency key")
    async with database.sessions.begin() as session:
        # Match the worker's job-then-run lock order.
        jobs = (
            await session.scalars(
                select(Job)
                .where(Job.run_id == run_id, Job.project_id == project_id)
                .order_by(Job.id)
                .with_for_update()
            )
        ).all()
        run = await session.scalar(
            select(Run).where(Run.id == run_id, Run.project_id == project_id).with_for_update()
        )
        if run is None or run.effective_config.get("workflow") != "research":
            raise ScopedNotFound
        prior = await session.scalar(
            select(ReportReview).where(
                ReportReview.run_id == run_id, ReportReview.idempotency_key == key
            )
        )
        if prior is not None:
            if (prior.revision, prior.decision, prior.feedback) != (
                payload.revision,
                payload.decision,
                payload.feedback,
            ):
                raise RunConflict("Idempotency key describes another review")
            return prior
        if (
            run.status != "awaiting_review"
            or payload.revision != current_revision(run)
            or await session.get(ReportRevision, (run_id, project_id, payload.revision)) is None
        ):
            raise RunConflict("Run is not awaiting review of this report revision")
        # The draft may be visible before the worker finishes its queue acknowledgement.
        for job in jobs:
            if job.status in ("queued", "running"):
                job.status = "succeeded"
                job.lease_owner = job.lease_token = job.lease_expires_at = None
        review_id = uuid4()
        review = ReportReview(
            id=review_id,
            project_id=project_id,
            run_id=run_id,
            idempotency_key=key,
            **payload.model_dump(),
        )
        session.add_all(
            [
                review,
                Job(
                    project_id=project_id,
                    run_id=run_id,
                    kind="review",
                    dedup_key=f"review:{review_id}",
                ),
            ]
        )
        run.status = "queued"
        event(
            run,
            session,
            "review_queued",
            {"review_id": str(review_id), "revision": payload.revision},
        )
        return review
