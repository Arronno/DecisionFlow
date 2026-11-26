"""Atomic run submission, scoped reads, and deliberate quota resume."""

import re
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from decisionflow.config import Settings
from decisionflow.persistence.database import Database
from decisionflow.persistence.models import Job, LLMAttempt, Project, Run, RunEvent, Thread


class RunConflict(ValueError):
    pass


class ScopedNotFound(LookupError):
    pass


def event(
    run: Run, session: AsyncSession, name: str, details: dict[str, Any] | None = None
) -> None:
    run.event_sequence += 1
    session.add(
        RunEvent(run_id=run.id, sequence=run.event_sequence, event_type=name, details=details or {})
    )


def snapshot(settings: Settings, live: bool, smoke: bool) -> dict[str, Any]:
    return {
        "mode": settings.llm_mode,
        "model": settings.gemini_model,
        "allow_live": live,
        "max_calls": min(settings.max_llm_calls_per_run, 2)
        if smoke
        else settings.max_llm_calls_per_run,
        "max_input": settings.llm_max_input_tokens_per_run,
        "max_output": settings.llm_max_output_tokens_per_run,
        "output_per_call": settings.llm_max_output_tokens,
        "request_timeout": settings.llm_request_timeout_seconds,
        "max_retries": 0 if smoke else settings.llm_max_retries,
        "provider_label": settings.provider_project_label,
        "requests_per_minute": settings.gemini_requests_per_minute,
        "tokens_per_minute": settings.gemini_input_tokens_per_minute,
    }


async def submit(
    database: Database,
    project_id: UUID,
    question: str,
    key: str,
    thread_id: UUID | None = None,
    allow_live: bool = False,
    smoke: bool = False,
    *,
    workflow: str = "diagnostic",
) -> Run:
    if (
        not re.fullmatch(r"[A-Za-z0-9_-]{1,120}", key)
        or not question.strip()
        or len(question) > 4000
        or "\x00" in question
    ):
        raise RunConflict("Invalid run submission")
    if workflow not in ("diagnostic", "research"):
        raise RunConflict("Unknown workflow")
    settings = database.settings
    if settings.llm_mode == "gemini" and not allow_live:
        raise RunConflict("Gemini runs require explicit allow_live=true")
    try:
        async with database.sessions.begin() as session:
            # Serialize submissions within a project, including idempotency replays.
            if (
                await session.scalar(
                    select(Project).where(Project.id == project_id).with_for_update()
                )
                is None
            ):
                raise ScopedNotFound
            existing = await session.scalar(
                select(Run).where(Run.project_id == project_id, Run.idempotency_key == key)
            )
            if existing is not None:
                requested = str(thread_id) if thread_id else None
                if (
                    existing.question != question
                    or existing.effective_config.get("workflow", "diagnostic") != workflow
                    or existing.effective_config.get("requested_thread") != requested
                    or existing.effective_config["allow_live"] != allow_live
                ):
                    raise RunConflict("Idempotency key describes another request")
                return existing
            if thread_id is None:
                thread = Thread(
                    project_id=project_id,
                    title="Research" if workflow == "research" else "Diagnostic",
                )
                session.add(thread)
                await session.flush()
                thread_id = thread.id
                requested_thread = None
            else:
                if (
                    await session.scalar(
                        select(Thread).where(
                            Thread.id == thread_id, Thread.project_id == project_id
                        )
                    )
                    is None
                ):
                    raise ScopedNotFound
                requested_thread = str(thread_id)
            config = snapshot(settings, allow_live, smoke)
            config["requested_thread"] = requested_thread
            config["workflow"] = workflow
            if workflow == "research":
                from decisionflow.knowledge.embedding_model import FINGERPRINT
                from decisionflow.services.conversation import snapshot as context_snapshot

                config["context_policy"] = {
                    field: getattr(settings, field)
                    for field in (
                        "context_input_target",
                        "context_window_tokens",
                        "context_thinking_reserve",
                    )
                }
                config["context_snapshot"] = await context_snapshot(
                    session, project_id, thread_id, question
                )
                config["knowledge_policy"] = {
                    "fingerprint": FINGERPRINT,
                    **{
                        field: getattr(settings, field)
                        for field in (
                            "knowledge_top_k",
                            "knowledge_min_score",
                            "knowledge_candidate_limit",
                            "knowledge_timeout_seconds",
                        )
                    },
                }
                from decisionflow.workflow.contracts import WorkflowLimits

                config["limits"] = WorkflowLimits(
                    max_role_calls=settings.max_llm_calls_per_run,
                    max_research_rounds=settings.max_research_rounds,
                    node_timeout_seconds=settings.llm_request_timeout_seconds,
                    active_deadline_seconds=settings.llm_active_deadline_seconds,
                ).model_dump(mode="json")
                config["research_policy"] = {
                    field: getattr(settings, field)
                    for field in (
                        "research_allowed_hosts",
                        "research_curated_urls",
                        "research_cache_seconds",
                        "research_timeout_seconds",
                        "research_max_bytes",
                        "research_max_characters",
                    )
                }
            run = Run(
                id=uuid4(),
                project_id=project_id,
                thread_id=thread_id,
                question=question,
                effective_config=config,
                idempotency_key=key,
                remaining_seconds=settings.llm_active_deadline_seconds,
                event_sequence=0,
            )
            session.add(run)
            await session.flush()
            session.add(
                Job(project_id=project_id, run_id=run.id, kind="run", dedup_key=f"run:{run.id}")
            )
            event(run, session, "queued")
            return run
    except IntegrityError:
        raise RunConflict("Thread already has an active run") from None


async def read(database: Database, project_id: UUID, run_id: UUID) -> dict[str, Any]:
    async with database.sessions() as session:
        run = await session.scalar(
            select(Run).where(Run.id == run_id, Run.project_id == project_id)
        )
        if run is None:
            raise ScopedNotFound
        attempts = (
            await session.scalars(
                select(LLMAttempt)
                .where(LLMAttempt.run_id == run_id)
                .order_by(LLMAttempt.created_at)
            )
        ).all()
        events = (
            await session.scalars(
                select(RunEvent).where(RunEvent.run_id == run_id).order_by(RunEvent.sequence)
            )
        ).all()
        return {
            "id": str(run.id),
            "project_id": str(run.project_id),
            "thread_id": str(run.thread_id),
            "status": run.status,
            "result": run.result,
            "stop_reason": run.stop_reason,
            "next_retry_at": run.next_retry_at,
            "resume_count": run.resume_count,
            "usage": [
                {
                    "node": a.node,
                    "attempt": a.attempt,
                    "model": a.model,
                    "outcome": a.outcome,
                    "reserved_input_tokens": a.reserved_input_tokens,
                    "reserved_output_tokens": a.reserved_output_tokens,
                    "actual_input_tokens": a.actual_input_tokens,
                    "actual_output_tokens": a.actual_output_tokens,
                    "usage_details": a.usage_details,
                    "latency_ms": a.latency_ms,
                    "error_category": a.error_category,
                }
                for a in attempts
            ],
            "events": [
                {"sequence": e.sequence, "type": e.event_type, "details": e.details} for e in events
            ],
        }


async def resume(database: Database, project_id: UUID, run_id: UUID, key: str) -> Run:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,120}", key):
        raise RunConflict("Invalid idempotency key")
    async with database.sessions.begin() as session:
        # Match worker lock order (jobs, then run) and retire old claims atomically.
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
        if run is None:
            raise ScopedNotFound
        dedup = f"resume:{run.id}:{key}"
        existing = await session.scalar(
            select(Job.id).where(Job.project_id == project_id, Job.dedup_key == dedup)
        )
        if existing is not None:
            return run
        now = await session.scalar(select(func.clock_timestamp()))
        assert now is not None
        if (
            run.status != "paused_quota"
            or run.resume_count >= 2
            or (run.next_retry_at and run.next_retry_at > now)
        ):
            raise RunConflict("Run cannot resume yet or has exhausted its resume limit")
        for job in jobs:
            if job.status in ("queued", "running"):
                job.status = "succeeded"
                job.lease_owner = job.lease_token = job.lease_expires_at = None
        run.status = "queued"
        run.stop_reason = None
        run.next_retry_at = None
        run.node_attempts = 0
        run.resume_count += 1
        session.add(Job(project_id=project_id, run_id=run.id, kind="run", dedup_key=dedup))
        event(run, session, "resumed")
        return run
