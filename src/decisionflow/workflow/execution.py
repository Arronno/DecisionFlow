"""Fenced worker execution, durable role responses and PostgreSQL graph recovery."""

import asyncio
import json
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import datetime, timedelta
from time import perf_counter
from typing import Any
from uuid import UUID

import httpx
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import ChannelVersions, Checkpoint, CheckpointMetadata
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from pydantic import JsonValue
from sqlalchemy import String, cast, select

from decisionflow.config import Settings
from decisionflow.domain.research import DecisionBrief, ToolRequest, UsageSummary
from decisionflow.knowledge.embedding_model import FINGERPRINT
from decisionflow.knowledge.indexing import Embedder
from decisionflow.knowledge.retrieval import RetrievalService
from decisionflow.llm.adapters import ProviderFailure, Result
from decisionflow.llm.gate import Gate, Halt, owned, remaining, stop
from decisionflow.mcp.client import ProjectMCP
from decisionflow.persistence.checkpoints import checkpoint_saver
from decisionflow.persistence.database import Database
from decisionflow.persistence.models import Job, LLMAttempt, ReportReview, ReportRevision
from decisionflow.persistence.queue import Claim
from decisionflow.research.fetch import FetchPolicy, SafeFetcher, Snapshot
from decisionflow.research.tools import KnowledgeSearch, PersistedResearchTools
from decisionflow.services.context import ContextOverflow, assemble
from decisionflow.services.conversation import record
from decisionflow.services.reviews import REPORT_REVISION, current_revision
from decisionflow.services.runs import event
from decisionflow.workflow.contracts import (
    EvidenceBatch,
    ExecutionScope,
    ResearchRoles,
    ResearchTools,
    Role,
    WorkflowLimits,
)
from decisionflow.workflow.graph import SCHEMAS, ResearchWorkflow
from decisionflow.workflow.mock import MockResearchRoles, MockResearchTools
from decisionflow.workflow.roles import GeminiResearchRoles, role_messages


class ExecutionHalted(Exception):
    """Durable run state already records a quota pause or terminal budget failure."""


class FencedSaver(AsyncPostgresSaver):
    """Hold the queue-row lock while committing each checkpoint/pending write.

    An expired token cannot advance checkpoints after a replacement worker claims
    the job. Checkpoint I/O uses its dedicated connection, never the model client.
    """

    def __init__(self, saver: AsyncPostgresSaver, database: Database, claim: Claim) -> None:
        super().__init__(saver.conn)
        self.database, self.claim = database, claim

    async def aput(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        async with self.database.sessions.begin() as session:
            await owned(session, self.claim)
            return await super().aput(config, checkpoint, metadata, new_versions)

    async def aput_writes(
        self,
        config: RunnableConfig,
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        async with self.database.sessions.begin() as session:
            await owned(session, self.claim)
            await super().aput_writes(config, writes, task_id, task_path)


class FixtureFetcher(SafeFetcher):
    """Mock runs persist synthetic evidence without constructing an HTTP client."""

    def __init__(self) -> None:
        super().__init__(FetchPolicy(hosts=("example.com",)))

    async def fetch(self, value: str) -> Snapshot:
        canonical = str(self.policy.canonical(value))
        if canonical != "https://example.com/fixture":
            from decisionflow.research.fetch import ResearchFailure

            raise ResearchFailure("policy_denied", "Only the synthetic fixture is available")
        return Snapshot(canonical, canonical, "Synthetic fixture", MockResearchTools().text)


class FencedTools:
    def __init__(self, delegate: ResearchTools, guard: Callable[[], Awaitable[None]]) -> None:
        self.delegate, self.guard = delegate, guard

    async def collect(
        self,
        requests: tuple[ToolRequest, ...],
        *,
        research_round: int,
    ) -> EvidenceBatch:
        await self.guard()
        batch = await self.delegate.collect(requests, research_round=research_round)
        await self.guard()
        return batch

    async def snapshots(self, source_ids: tuple[UUID, ...]) -> Mapping[UUID, str]:
        await self.guard()
        result = await self.delegate.snapshots(source_ids)
        await self.guard()
        return result


class DurableRoles:
    def __init__(self, database: Database, claim: Claim, delegate: ResearchRoles) -> None:
        self.database, self.claim, self.delegate = database, claim, delegate
        self.gate = Gate(database)

    async def invoke(
        self,
        role: Role,
        context: Mapping[str, JsonValue],
        *,
        repair: bool = False,
    ) -> object:
        node = f"research:{role}:{context.get('research_round', 0)}:{int(repair)}"
        if context.get("revision_feedback"):
            node += f":revision:{context['report_revision']}"
        async with self.database.sessions.begin() as session:
            run, now = await owned(session, self.claim)
            if run.status not in ("queued", "running"):
                raise ExecutionHalted
            if remaining(run, now) <= 0:
                stop(run, session, now, Halt("deadline_exhausted"))
                cached = None
                expired = True
            else:
                cached = run.result.get(node)
                context = {
                    **context,
                    "source_catalog": run.effective_config.get("research_policy", {}).get(
                        "research_curated_urls", []
                    ),
                }
                frozen_context = run.effective_config.get("context_snapshot", {})
                context_policy = run.effective_config.get("context_policy", {})
                output_limit = run.effective_config["output_per_call"]
                expired = False
        if expired:
            raise ExecutionHalted
        if cached is not None:
            return cached["output"]
        # Include the actual role prompt, structured schema and all evidence in the
        # conservative byte-based input reservation, not just the user's question.
        overhead = (
            len(json.dumps(SCHEMAS[role].model_json_schema()).encode())
            + sum(len(str(message.content).encode()) for message in role_messages(role, {}, repair))
            + 1500
        )
        try:
            context, prompt_estimate = assemble(
                context,
                frozen_context,
                overhead=(overhead + 1) // 2,
                target=context_policy.get("context_input_target", 12000),
                window=context_policy.get("context_window_tokens", 32000),
                output=output_limit,
                thinking=context_policy.get("context_thinking_reserve", 1024),
            )
        except ContextOverflow:
            async with self.database.sessions.begin() as session:
                run, now = await owned(session, self.claim)
                stop(run, session, now, Halt("context_budget_exhausted"))
            raise ExecutionHalted from None
        # Keep the stricter byte-based quota reservation used by the provider gate.
        estimate = len(json.dumps(dict(context), ensure_ascii=True).encode()) + overhead
        try:
            reservation = await self.gate.reserve(self.claim, node, estimate)
        except Halt:
            await self.gate.pause_pending(self.claim)
            raise ExecutionHalted from None
        if reservation is None:
            raise ExecutionHalted
        async with self.database.sessions.begin() as session:
            run, _ = await owned(session, self.claim)
            event(
                run,
                session,
                "context_assembled",
                {
                    "node": node,
                    "estimated_tokens": prompt_estimate,
                    "estimate_method": "ascii_json_bytes_div_2",
                    "estimated": True,
                },
            )
        started = perf_counter()
        result, failure = None, None
        try:
            async with asyncio.timeout(reservation.timeout):
                output = await self.delegate.invoke(role, context, repair=repair)
            # JSON round-trip bounds and sanitizes durable response storage.
            payload = json.dumps(output, ensure_ascii=True)
            if len(payload.encode()) > 200_000 or "\\u0000" in payload:
                raise ProviderFailure("invalid_response")
            result = Result(
                {"output": json.loads(payload)}, dict(getattr(self.delegate, "last_usage", {}))
            )
        except asyncio.CancelledError:
            raise
        except ProviderFailure as exc:
            failure = exc
        except TimeoutError:
            failure = ProviderFailure("timeout", True, ambiguous=True)
        except (TypeError, ValueError):
            failure = ProviderFailure("invalid_response")
        if failure is not None and getattr(self.delegate, "last_usage", {}):
            result = Result({}, dict(getattr(self.delegate, "last_usage", {})))
        again = await self.gate.settle(
            self.claim,
            reservation,
            result,
            failure,
            int((perf_counter() - started) * 1000),
            retry_delay=2 ** min(reservation.failures, 5),
        )
        if failure is not None or result is None:
            if again:
                await self.gate.pause_pending(self.claim)
            raise ExecutionHalted
        # A response may have exceeded reported usage/deadline even if it arrived.
        async with self.database.sessions.begin() as session:
            run, _ = await owned(session, self.claim)
            if run.status != "running":
                raise ExecutionHalted
        return result.data["output"]

    async def usage(self) -> UsageSummary:
        async with self.database.sessions.begin() as session:
            run, _ = await owned(session, self.claim)
            attempts = (
                await session.scalars(select(LLMAttempt).where(LLMAttempt.run_id == run.id))
            ).all()
        return UsageSummary(
            physical_attempts=len(attempts),
            reserved_input_tokens=sum(a.reserved_input_tokens for a in attempts),
            reserved_output_tokens=sum(a.reserved_output_tokens for a in attempts),
            actual_input_tokens=sum(a.actual_input_tokens or 0 for a in attempts)
            if all(a.actual_input_tokens is not None for a in attempts)
            else None,
            actual_output_tokens=sum(a.actual_output_tokens or 0 for a in attempts)
            if all(a.actual_output_tokens is not None for a in attempts)
            else None,
        )


def research_settings(current: Settings, frozen: Mapping[str, Any]) -> Settings:
    """Preserve frozen policy while permitting operator restrictions to tighten it."""
    policy = dict(frozen)
    policy["research_allowed_hosts"] = tuple(
        host for host in policy["research_allowed_hosts"] if host in current.research_allowed_hosts
    )
    policy["research_curated_urls"] = tuple(
        url
        for url in policy["research_curated_urls"]
        if httpx.URL(url).host in policy["research_allowed_hosts"]
    )
    for field in ("research_max_bytes", "research_max_characters", "research_timeout_seconds"):
        policy[field] = min(policy[field], getattr(current, field))
    return Settings.model_validate({**current.model_dump(), **policy})


async def prepare_review(database: Database, claim: Claim) -> ReportReview | None:
    """Apply a terminal decision or return a revision request for synthesis."""
    async with database.sessions.begin() as session:
        run, _ = await owned(session, claim)
        if run.status not in ("queued", "running"):
            return None
        review = await session.scalar(
            select(ReportReview)
            .join(Job, Job.run_id == ReportReview.run_id)
            .where(
                Job.id == claim.id,
                ReportReview.project_id == run.project_id,
                ReportReview.revision == current_revision(run),
                Job.dedup_key == "review:" + cast(ReportReview.id, String),
            )
        )
        if review is None:
            raise ValueError("Missing persisted review")
        if review.decision == "revise":
            return review
        report = DecisionBrief.model_validate(run.result["report"])
        scope = ExecutionScope(project_id=run.project_id, thread_id=run.thread_id, run_id=run.id)
        question = run.question
        limits = WorkflowLimits.model_validate(run.effective_config["limits"])
    async with checkpoint_saver(database.settings) as raw:
        workflow = ResearchWorkflow(
            scope,
            question,
            MockResearchRoles(),
            MockResearchTools(),
            checkpointer=FencedSaver(raw, database, claim),
            limits=limits,
            interrupt_for_review=True,
        )
        status = await workflow.resolve_review(review.decision, report, review.revision)
    async with database.sessions.begin() as session:
        run, _ = await owned(session, claim)
        run.status = status
        event(run, session, status, {"review_id": str(review.id), "revision": review.revision})
    return None


async def execute(
    database: Database,
    claim: Claim,
    *,
    roles: ResearchRoles | None = None,
    tools: ResearchTools | None = None,
    embedder: Embedder | None = None,
) -> None:
    revision_request = None
    if claim.kind == "review":
        revision_request = await prepare_review(database, claim)
        if revision_request is None:
            return
    async with database.sessions.begin() as session:
        run, now = await owned(session, claim)
        if run.status not in ("queued", "running"):
            return
        if run.effective_config.get("workflow") != "research":
            raise ValueError("Research worker received a different workflow")
        scope = ExecutionScope(project_id=run.project_id, thread_id=run.thread_id, run_id=run.id)
        config, question = dict(run.effective_config), run.question
        prior = run.result.get("report")
        revision = current_revision(run)
        if claim.kind == "run" and prior is not None:
            # A quota-resume job uses the original review and frozen report.
            revision_request = await session.scalar(
                select(ReportReview).where(
                    ReportReview.run_id == run.id,
                    ReportReview.project_id == run.project_id,
                    ReportReview.revision == revision,
                    ReportReview.decision == "revise",
                )
            )
        if (
            config["mode"] != database.settings.llm_mode
            or config["provider_label"] != database.settings.provider_project_label
            or (config["mode"] == "gemini" and not config["allow_live"])
        ):
            stop(run, session, now, Halt("provider_configuration_changed"))
            return
        if remaining(run, now) <= 0:
            stop(run, session, now, Halt("deadline_exhausted"))
            return
        if run.active_since is None:
            run.active_since = now
        run.status = "running"
        available = remaining(run, now)
        created = run.created_at
        event(run, session, "research_started")
    limits = WorkflowLimits.model_validate(config["limits"])
    # A virtual clock counts durable active time, excluding explicit quota pauses.
    consumed = limits.active_deadline_seconds - available
    started = perf_counter()

    def clock() -> datetime:
        return created + timedelta(seconds=consumed + perf_counter() - started)

    async def guard() -> None:
        async with database.sessions.begin() as session:
            current, stamp = await owned(session, claim)
            if current.status not in ("queued", "running"):
                raise ExecutionHalted
            if remaining(current, stamp) <= 0:
                stop(current, session, stamp, Halt("deadline_exhausted"))
                expired = True
            else:
                expired = False
        if expired:
            raise ExecutionHalted

    client: GeminiResearchRoles | None = None
    if roles is None:
        if config["mode"] == "mock":
            roles = MockResearchRoles()
        else:
            settings = database.settings.model_copy(
                update={
                    "llm_mode": config["mode"],
                    "gemini_model": config["model"],
                    "llm_max_output_tokens": config["output_per_call"],
                    "llm_request_timeout_seconds": config["request_timeout"],
                }
            )
            client = GeminiResearchRoles(settings)
            roles = client
    durable = DurableRoles(database, claim, roles)
    if tools is None:
        policy = dict(config.get("knowledge_policy", {}))
        fingerprint = policy.pop("fingerprint", FINGERPRINT)
        knowledge_settings = database.settings.model_copy(update=policy)
        retrieval: KnowledgeSearch
        if embedder is None:
            retrieval = ProjectMCP(knowledge_settings, scope, fingerprint)
        else:
            retrieval = RetrievalService(
                database, knowledge_settings, embedder, fingerprint=fingerprint
            )
        if config["mode"] == "mock":
            tools = PersistedResearchTools(
                database, scope, FixtureFetcher(), retrieval=retrieval, claim=claim
            )
        else:
            settings = research_settings(database.settings, config["research_policy"])
            tools = PersistedResearchTools.from_settings(
                database, scope, settings, retrieval=retrieval, claim=claim
            )
    try:
        async with checkpoint_saver(database.settings) as raw:
            saver = FencedSaver(raw, database, claim)
            workflow = ResearchWorkflow(
                scope,
                question,
                durable,
                FencedTools(tools, guard),
                checkpointer=saver,
                limits=limits,
                clock=clock,
                usage_reader=durable.usage,
                execution_guard=guard,
                interrupt_for_review=True,
            )
            async with asyncio.timeout(available):
                if revision_request is None:
                    previous = await workflow.graph.aget_state(workflow.config)
                    result = await workflow.run(resume=bool(previous.values))
                else:
                    result = await workflow.resume_revision(
                        revision, DecisionBrief.model_validate(prior), revision_request.feedback
                    )
            async with database.sessions.begin() as session:
                current, stamp = await owned(session, claim)
                if current.status != "running":
                    raise ExecutionHalted
                if remaining(current, stamp) <= 0:
                    stop(current, session, stamp, Halt("deadline_exhausted"))
                    return
                current.remaining_seconds = max(0, remaining(current, stamp))
                current.active_since = None
                current.status = result["status"]
                current.stop_reason = result.get("stop_reason")
                details = {"reason": current.stop_reason} if current.stop_reason else {}
                if current.status == "awaiting_review":
                    report = DecisionBrief.model_validate(result["report"])
                    published_revision = result.get("report_revision", REPORT_REVISION)
                    expected_revision = revision + 1 if revision_request else REPORT_REVISION
                    if published_revision != expected_revision:
                        raise ValueError("Unexpected report revision")
                    payload = report.model_dump(mode="json")
                    session.add(
                        ReportRevision(
                            run_id=current.id,
                            project_id=current.project_id,
                            revision=published_revision,
                            report=payload,
                        )
                    )
                    current.result = {
                        **current.result,
                        "report": payload,
                        "report_revision": published_revision,
                    }
                    await record(session, current, report.executive_summary)
                    details = {"revision": published_revision}
                event(current, session, current.status, details)
    except ExecutionHalted:
        # The failed graph node stays pending; explicit resume uses its checkpoint.
        return
    except TimeoutError:
        async with database.sessions.begin() as session:
            current, stamp = await owned(session, claim)
            if current.status in ("queued", "running"):
                stop(current, session, stamp, Halt("deadline_exhausted"))
    finally:
        if client is not None:
            await client.close()
