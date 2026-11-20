"""Durable reservations and global provider fencing; no transaction spans I/O."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from decisionflow.llm.adapters import ProviderFailure, Result
from decisionflow.persistence.database import Database
from decisionflow.persistence.models import Job, LLMAttempt, ProviderGate, QuotaWindow, Run
from decisionflow.persistence.queue import Claim
from decisionflow.services.runs import event


class LostClaim(RuntimeError):
    pass


class Halt(Exception):
    def __init__(self, reason: str, pause: bool = False, retry_at: datetime | None = None) -> None:
        self.reason, self.pause, self.retry_at = reason, pause, retry_at


@dataclass(frozen=True)
class Reservation:
    id: UUID
    node: str
    question: str
    config: dict[str, Any]
    timeout: float
    failures: int


async def owned(session: AsyncSession, claim: Claim) -> tuple[Run, datetime]:
    job = await session.scalar(
        select(Job)
        .where(
            Job.id == claim.id,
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
        or job.run_id is None
    ):
        raise LostClaim
    run = await session.scalar(
        select(Run)
        .where(Run.id == job.run_id, Run.project_id == claim.project_id)
        .with_for_update()
    )
    if run is None:
        raise LostClaim
    return run, now


def remaining(run: Run, now: datetime) -> float:
    return run.remaining_seconds - (
        (now - run.active_since).total_seconds() if run.active_since else 0
    )


def stop(run: Run, session: AsyncSession, now: datetime, halt: Halt) -> None:
    run.remaining_seconds = max(0, remaining(run, now))
    run.active_since = None
    run.status = "paused_quota" if halt.pause else "failed"
    run.stop_reason = halt.reason
    run.next_retry_at = halt.retry_at
    event(run, session, run.status, {"reason": halt.reason})


class Gate:
    def __init__(self, database: Database) -> None:
        self.database = database

    async def reserve(self, claim: Claim, node: str, input_tokens: int) -> Reservation | None:
        async with self.database.sessions.begin() as session:
            run, now = await owned(session, claim)
            if run.status not in ("queued", "running"):
                return None
            config = run.effective_config
            if run.active_since is None:
                run.active_since = now
            run.status = "running"
            output = config["output_per_call"]
            attempts = (
                await session.scalars(select(LLMAttempt).where(LLMAttempt.run_id == run.id))
            ).all()
            # A previous process may have dispatched but never recorded a response.
            for attempt in attempts:
                if attempt.outcome == "reserved":
                    attempt.outcome = "ambiguous"
                    attempt.error_category = "worker_interrupted"
            reason = None
            if (
                config["mode"] != self.database.settings.llm_mode
                or config["provider_label"] != self.database.settings.provider_project_label
                or (config["mode"] == "gemini" and not config["allow_live"])
            ):
                reason = "provider_configuration_changed"
            if reason:
                pass
            elif remaining(run, now) <= 0:
                reason = "deadline_exhausted"
            elif len(attempts) >= config["max_calls"]:
                reason = "call_budget_exhausted"
            elif (
                sum(max(a.reserved_input_tokens, a.actual_input_tokens or 0) for a in attempts)
                + input_tokens
                > config["max_input"]
            ):
                reason = "input_budget_exhausted"
            elif (
                sum(max(a.reserved_output_tokens, a.actual_output_tokens or 0) for a in attempts)
                + output
                > config["max_output"]
            ):
                reason = "output_budget_exhausted"
            elif run.node_attempts >= config["max_retries"] + 1:
                reason = "attempts_exhausted"
            if reason:
                stop(run, session, now, Halt(reason))
                return None
            if run.next_retry_at and run.next_retry_at > now:
                raise Halt("retry_pending", True, run.next_retry_at)
            label = f"{config['mode']}:{config['provider_label']}"
            await session.execute(insert(ProviderGate).values(label=label).on_conflict_do_nothing())
            gate = (
                await session.scalars(
                    select(ProviderGate).where(ProviderGate.label == label).with_for_update()
                )
            ).one()
            wait = max((t for t in (gate.active_until, gate.cooldown_until) if t), default=now)
            if wait > now:
                stop(run, session, now, Halt("provider_busy", True, wait))
                return None
            if config["mode"] == "gemini":
                recent = (
                    await session.scalars(
                        select(LLMAttempt).where(
                            LLMAttempt.provider_label == label,
                            LLMAttempt.created_at > now - timedelta(seconds=60),
                        )
                    )
                ).all()
                if (
                    len(recent) >= config["requests_per_minute"]
                    or sum(max(a.reserved_input_tokens, a.actual_input_tokens or 0) for a in recent)
                    + input_tokens
                    > config["tokens_per_minute"]
                ):
                    retry = min((a.created_at for a in recent), default=now) + timedelta(seconds=61)
                    stop(run, session, now, Halt("local_rate_limit", True, retry))
                    return None
            run.node_attempts += 1
            identity = uuid4()
            timeout = min(config["request_timeout"], remaining(run, now))
            # Keep an uncertainty margin after timeouts/crashes before another dispatch.
            gate.active_attempt = identity
            gate.active_until = now + timedelta(
                seconds=timeout + self.database.settings.worker_lease_seconds
            )
            minute = now.replace(second=0, microsecond=0)
            await session.execute(
                insert(QuotaWindow)
                .values(
                    provider_label=label,
                    window_start=minute,
                    reserved_requests=1,
                    reserved_tokens=input_tokens,
                )
                .on_conflict_do_update(
                    index_elements=[QuotaWindow.provider_label, QuotaWindow.window_start],
                    set_={
                        "reserved_requests": QuotaWindow.reserved_requests + 1,
                        "reserved_tokens": QuotaWindow.reserved_tokens + input_tokens,
                    },
                )
            )
            session.add(
                LLMAttempt(
                    id=identity,
                    run_id=run.id,
                    node=node,
                    attempt=1 + sum(a.node == node for a in attempts),
                    model=config["model"] if config["mode"] == "gemini" else "mock",
                    provider_label=label,
                    reserved_input_tokens=input_tokens,
                    reserved_output_tokens=output,
                )
            )
            event(run, session, "attempt_reserved", {"node": node})
            return Reservation(identity, node, run.question, config, timeout, run.node_attempts - 1)

    async def settle(
        self,
        claim: Claim,
        reservation: Reservation,
        result: Result | None,
        failure: ProviderFailure | None,
        latency: int,
        retry_delay: float = 0,
    ) -> bool:
        async with self.database.sessions.begin() as session:
            run, now = await owned(session, claim)
            if run.status != "running":
                raise LostClaim
            attempt = await session.get(LLMAttempt, reservation.id)
            if attempt is None or attempt.outcome != "reserved":
                raise LostClaim
            gate = (
                await session.scalars(
                    select(ProviderGate)
                    .where(ProviderGate.label == attempt.provider_label)
                    .with_for_update()
                )
            ).one()
            if gate.active_attempt != attempt.id:
                raise LostClaim
            attempt.latency_ms = latency
            attempt.finished_at = now
            if result is not None:
                attempt.usage_details = {
                    k: v
                    for k, v in result.usage.items()
                    if k
                    in (
                        "input_tokens",
                        "output_tokens",
                        "total_tokens",
                        "input_token_details",
                        "output_token_details",
                    )
                }
                attempt.actual_input_tokens = result.usage.get("input_tokens")
                attempt.actual_output_tokens = result.usage.get("output_tokens")
            if failure and result is not None:
                all_attempts = (
                    await session.scalars(select(LLMAttempt).where(LLMAttempt.run_id == run.id))
                ).all()
                if (
                    sum(
                        max(a.reserved_input_tokens, a.actual_input_tokens or 0)
                        for a in all_attempts
                    )
                    > reservation.config["max_input"]
                    or sum(
                        max(a.reserved_output_tokens, a.actual_output_tokens or 0)
                        for a in all_attempts
                    )
                    > reservation.config["max_output"]
                ):
                    attempt.outcome = "ambiguous" if failure.ambiguous else "failed"
                    attempt.error_category = failure.category
                    if not failure.ambiguous:
                        gate.active_attempt = gate.active_until = None
                    stop(run, session, now, Halt("reported_budget_exhausted"))
                    return False
            if failure:
                attempt.outcome = "ambiguous" if failure.ambiguous else "failed"
                attempt.error_category = failure.category
                if not failure.ambiguous:
                    gate.active_attempt = gate.active_until = None
                delay = max(retry_delay, failure.retry_after or 0)
                retry_at = now + timedelta(seconds=delay)
                # Cross-run cooldown also acts as a short circuit breaker on outages.
                gate.cooldown_until = retry_at
                event(run, session, "attempt_failed", {"category": failure.category})
                if failure.quota and (
                    not failure.retryable
                    or run.node_attempts > reservation.config["max_retries"]
                    or delay >= remaining(run, now)
                ):
                    stop(
                        run,
                        session,
                        now,
                        Halt(
                            failure.category,
                            True,
                            retry_at
                            if failure.retry_after is not None or failure.retryable
                            else None,
                        ),
                    )
                    return False
                if (
                    not failure.retryable
                    or run.node_attempts > reservation.config["max_retries"]
                    or delay >= remaining(run, now)
                ):
                    stop(run, session, now, Halt(failure.category))
                    return False
                run.next_retry_at = retry_at
                return True
            assert result is not None
            attempt.outcome = "succeeded"
            gate.active_attempt = gate.active_until = None
            gate.cooldown_until = None
            all_attempts = (
                await session.scalars(select(LLMAttempt).where(LLMAttempt.run_id == run.id))
            ).all()
            if (
                sum(max(a.reserved_input_tokens, a.actual_input_tokens or 0) for a in all_attempts)
                > reservation.config["max_input"]
                or sum(
                    max(a.reserved_output_tokens, a.actual_output_tokens or 0) for a in all_attempts
                )
                > reservation.config["max_output"]
            ):
                stop(run, session, now, Halt("reported_budget_exhausted"))
                return False
            if remaining(run, now) <= 0:
                stop(run, session, now, Halt("deadline_exhausted"))
                return False
            run.result = {**run.result, reservation.node: result.data}
            run.next_retry_at = None
            run.node_attempts = 0
            event(run, session, "step_completed", {"node": reservation.node})
            if reservation.node == "tool_call":
                run.remaining_seconds = max(0, remaining(run, now))
                run.active_since = None
                run.status = "succeeded"
                event(run, session, "succeeded")
            return False

    async def state(self, claim: Claim) -> tuple[str, str, str]:
        async with self.database.sessions.begin() as session:
            run, _ = await owned(session, claim)
            node = "tool_call" if "structured" in run.result else "structured"
            return run.status, node, run.question

    async def pause_pending(self, claim: Claim) -> None:
        async with self.database.sessions.begin() as session:
            run, now = await owned(session, claim)
            stop(run, session, now, Halt("retry_pending", True, run.next_retry_at))
