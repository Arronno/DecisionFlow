"""Bounded checkpointed research graph with injectable role, tool and execution guards."""

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, cast

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from langsmith import tracing_context
from pydantic import TypeAdapter, ValidationError

from decisionflow.domain.research import (
    Analysis,
    Contract,
    DecisionBrief,
    ResearchError,
    ResearchPlan,
    ToolRequest,
    UsageSummary,
    Verification,
)
from decisionflow.workflow.contracts import (
    EvidenceBatch,
    ExecutionScope,
    ResearchRoles,
    ResearchTools,
    Role,
    WorkflowLimits,
)
from decisionflow.workflow.state import EvidenceMap, ResearchState, merge_evidence, validate_state

PROMPT_VERSION = "research-v1"
SCHEMAS: dict[Role, type[Contract]] = {
    "planner": ResearchPlan,
    "analysis": Analysis,
    "verification": Verification,
    "synthesis": DecisionBrief,
}
REQUESTS = TypeAdapter(tuple[ToolRequest, ...])


class WorkflowStopped(Exception):
    def __init__(self, reason: str, *, cancelled: bool = False) -> None:
        self.reason, self.cancelled = reason, cancelled


class ResearchWorkflow:
    def __init__(
        self,
        scope: ExecutionScope,
        question: str,
        roles: ResearchRoles,
        tools: ResearchTools,
        *,
        checkpointer: BaseCheckpointSaver[Any],
        limits: WorkflowLimits | None = None,
        clock: Callable[[], datetime] | None = None,
        cancel: asyncio.Event | None = None,
        usage_reader: Callable[[], Awaitable[UsageSummary]] | None = None,
        execution_guard: Callable[[], Awaitable[None]] | None = None,
        interrupt_for_review: bool = False,
    ) -> None:
        self.usage_reader = usage_reader
        self.execution_guard = execution_guard
        self.scope = scope
        self.question = question.strip()
        self.roles, self.tools = roles, tools
        self.limits = limits or WorkflowLimits()
        self.clock = clock or (lambda: datetime.now(UTC))
        self.cancel = cancel or asyncio.Event()
        self.config: RunnableConfig = {
            "configurable": {"thread_id": scope.checkpoint_key},
            "recursion_limit": 64,
        }
        builder = StateGraph(ResearchState)
        builder.add_node("prepare", self.prepare)
        builder.add_node("planner", self.planner)
        builder.add_node("external", self.external)
        builder.add_node("knowledge", self.knowledge)
        builder.add_node("join", self.join)
        builder.add_node("analysis_node", self.analysis)
        builder.add_node("verification_node", self.verification)
        builder.add_node("repair", self.repair)
        builder.add_node("synthesis", self.synthesis)
        builder.add_node("validate_report", self.validate_report)
        builder.add_edge(START, "prepare")
        builder.add_conditional_edges(
            "prepare", self.continue_to_plan, {"planner": "planner", "end": END}
        )
        builder.add_conditional_edges(
            "planner",
            self.collect_or_end,
            {"external": "external", "knowledge": "knowledge", "end": END},
        )
        builder.add_edge(["external", "knowledge"], "join")
        builder.add_conditional_edges(
            "join", self.continue_to_analysis, {"analysis": "analysis_node", "end": END}
        )
        builder.add_conditional_edges(
            "analysis_node",
            self.continue_to_verification,
            {"verification": "verification_node", "end": END},
        )
        builder.add_conditional_edges(
            "verification_node",
            self.after_verification,
            {"repair": "repair", "synthesis": "synthesis", "end": END},
        )
        builder.add_conditional_edges(
            "repair",
            self.collect_or_end,
            {"external": "external", "knowledge": "knowledge", "end": END},
        )
        builder.add_conditional_edges(
            "synthesis", self.continue_to_validation, {"validate": "validate_report", "end": END}
        )
        if interrupt_for_review:
            builder.add_node("review", self.review)
            builder.add_conditional_edges(
                "validate_report",
                lambda state: "review" if state.get("status") == "awaiting_review" else "end",
                {"review": "review", "end": END},
            )
            builder.add_conditional_edges(
                "review",
                lambda state: "synthesis" if self.running(state) else "end",
                {"synthesis": "synthesis", "end": END},
            )
        else:
            builder.add_edge("validate_report", END)
        self.graph = builder.compile(checkpointer=checkpointer, name="research-v1")

    def checked(self, state: object) -> dict[str, Any]:
        data: dict[str, Any] = validate_state(
            state, expected_scope=self.scope.model_dump(mode="json")
        )
        if data["question"] != self.question or data["prompt_version"] != PROMPT_VERSION:
            raise ValueError("Execution question/prompt version cannot change")
        if "execution_limits" in data and data["execution_limits"] != self.limits.model_dump(
            mode="json"
        ):
            raise ValueError("Execution limits cannot change when resuming a checkpoint")
        if (
            int(data.get("role_calls", 0)) > self.limits.max_role_calls
            or int(data.get("tool_calls", 0)) > self.limits.max_tool_calls
        ):
            raise ValueError("Execution counters exceed their configured limits")
        if int(data.get("research_round", 0)) > self.limits.max_research_rounds:
            raise ValueError("Research rounds exceed their configured limit")
        return data

    def guard(self, data: Mapping[str, Any]) -> float:
        if self.cancel.is_set():
            raise WorkflowStopped("cancelled", cancelled=True)
        now = self.clock()
        if now.tzinfo is None:
            raise ValueError("Workflow clock must return timezone-aware timestamps")
        deadline = datetime.fromisoformat(data["deadline_at"])
        available = (deadline - now).total_seconds()
        if available <= 0:
            raise WorkflowStopped("deadline_exhausted")
        return min(available, self.limits.node_timeout_seconds)

    @staticmethod
    def stopped(exc: WorkflowStopped, **updates: Any) -> dict[str, Any]:
        return {
            **updates,
            "status": "cancelled" if exc.cancelled else "failed",
            "stop_reason": exc.reason,
        }

    async def run(self, *, resume: bool = False) -> dict[str, Any]:
        with tracing_context(enabled=False):
            snapshot = await self.graph.aget_state(self.config)
            if not resume and snapshot.values:
                raise ValueError("This execution already has checkpoints; resume it explicitly")
            if resume and not snapshot.values:
                raise ValueError("No checkpoint exists for this execution")
            initial = (
                None
                if resume
                else {
                    **self.scope.model_dump(mode="json"),
                    "question": self.question,
                    "schema_version": 1,
                    "prompt_version": PROMPT_VERSION,
                }
            )
            result = await self.graph.ainvoke(
                cast(ResearchState, initial), self.config, durability="sync"
            )
            # LangGraph v1 puts interrupt metadata alongside the state channels.
            result.pop("__interrupt__", None)
            return self.checked(result)

    async def resolve_review(self, decision: str, report: DecisionBrief, revision: int = 1) -> str:
        with tracing_context(enabled=False):
            snapshot = await self.graph.aget_state(self.config)
            data = self.checked(snapshot.values)
            if data.get("report_revision", 1) != revision or data.get(
                "report"
            ) != report.model_dump(mode="json"):
                raise ValueError("Review report does not match checkpoint")
            expected = {"approve": "approved", "reject": "rejected"}[decision]
            if snapshot.next == ("review",) and data["status"] == "awaiting_review":
                result = await self.graph.ainvoke(
                    Command(resume=decision), self.config, durability="sync"
                )
                data = self.checked(result)
            elif not snapshot.next and data["status"] == "awaiting_review":
                # Phase 3 checkpoints ended immediately after report validation.
                await self.graph.aupdate_state(self.config, {"status": expected}, as_node="review")
                return expected
            if data["status"] != expected:
                raise ValueError("Checkpoint does not match persisted review")
            return expected

    async def resume_revision(
        self, revision: int, report: DecisionBrief, feedback: str
    ) -> dict[str, Any]:
        with tracing_context(enabled=False):
            snapshot = await self.graph.aget_state(self.config)
            data = self.checked(snapshot.values)
            checkpoint_revision = data.get("report_revision", 1)
            if checkpoint_revision == revision + 1 and data.get("revision_feedback") == feedback:
                return await self.run(resume=True)
            if (
                checkpoint_revision != revision
                or data["status"] != "awaiting_review"
                or data.get("report") != report.model_dump(mode="json")
            ):
                raise ValueError("Revision request does not match checkpoint")
            if not snapshot.next:
                # Legacy Phase 3 drafts have no pending interrupt.
                await self.graph.aupdate_state(
                    self.config, self.revision_patch(revision, feedback), as_node="review"
                )
                return await self.run(resume=True)
            if snapshot.next != ("review",):
                raise ValueError("Checkpoint is not awaiting review")
            result = await self.graph.ainvoke(
                Command(resume={"feedback": feedback}), self.config, durability="sync"
            )
            result.pop("__interrupt__", None)
            return self.checked(result)

    @staticmethod
    def revision_patch(revision: int, feedback: str) -> dict[str, Any]:
        return {"status": "running", "report_revision": revision + 1, "revision_feedback": feedback}

    async def review(self, state: ResearchState) -> dict[str, Any]:
        data = self.checked(state)
        revision = data.get("report_revision", 1)
        decision = interrupt({"kind": "report_review", "revision": revision})
        if isinstance(decision, dict):
            return self.revision_patch(revision, decision["feedback"])
        return {"status": {"approve": "approved", "reject": "rejected"}[decision]}

    async def prepare(self, state: ResearchState) -> dict[str, Any]:
        self.checked(state)
        now = self.clock()
        data = {
            **state,
            "execution_limits": self.limits.model_dump(mode="json"),
            "as_of": now.isoformat(),
            "deadline_at": (
                now + timedelta(seconds=self.limits.active_deadline_seconds)
            ).isoformat(),
            "budget_snapshot": UsageSummary(
                physical_attempts=0, reserved_input_tokens=0, reserved_output_tokens=0
            ).model_dump(mode="json"),
            "role_calls": 0,
            "role_trace": [],
            "tool_calls": 0,
            "research_round": 0,
            "status": "running",
        }
        try:
            self.guard(data)
        except WorkflowStopped as exc:
            return self.stopped(exc)
        self.checked(data)
        return {key: value for key, value in data.items() if key not in state}

    async def authorize(self) -> None:
        if self.execution_guard is not None:
            await self.execution_guard()

    async def model_step(self, state: ResearchState, role: Role, field: str) -> dict[str, Any]:
        data = self.checked(state)
        calls, trace = int(data["role_calls"]), list(data["role_trace"])
        for repair in (False, True):
            try:
                await self.authorize()
                timeout = self.guard(data)
                if calls >= self.limits.max_role_calls:
                    raise WorkflowStopped("role_budget_exhausted")
                calls += 1
                trace.append(role)
                async with asyncio.timeout(timeout):
                    context = data
                    if role == "synthesis" and data.get("revision_feedback"):
                        # Verified material is already present in the synthesis context.
                        context = {**data}
                        draft = context.pop("report")
                        context["previous_draft"] = {
                            key: value
                            for key, value in draft.items()
                            if key
                            not in (
                                "analysis",
                                "verification",
                                "evidence",
                                "references",
                                "usage",
                                "question",
                                "as_of",
                                "coverage",
                            )
                        }
                    raw = await self.roles.invoke(role, context, repair=repair)
                self.guard(data)
                usage = await self.usage_reader() if self.usage_reader is not None else None
                if usage is not None and role == "synthesis" and isinstance(raw, dict):
                    raw = {**raw, "usage": usage.model_dump(mode="json")}
                artifact = SCHEMAS[role].model_validate(raw)
                patch = {
                    field: artifact.model_dump(mode="json"),
                    "role_calls": calls,
                    "role_trace": trace,
                }
                if usage is not None:
                    patch["budget_snapshot"] = usage.model_dump(mode="json")
                try:
                    self.checked({**data, **patch})
                except ValueError:
                    if repair:
                        return self.stopped(
                            WorkflowStopped("invalid_role_output"),
                            role_calls=calls,
                            role_trace=trace,
                        )
                    continue
                return patch
            except ValidationError:
                if repair:
                    return self.stopped(
                        WorkflowStopped("invalid_role_output"), role_calls=calls, role_trace=trace
                    )
            except TimeoutError:
                return self.stopped(
                    WorkflowStopped("role_timeout"), role_calls=calls, role_trace=trace
                )
            except WorkflowStopped as exc:
                return self.stopped(exc, role_calls=calls, role_trace=trace)
        raise AssertionError("Unreachable role repair loop")

    async def planner(self, state: ResearchState) -> dict[str, Any]:
        patch = await self.model_step(state, "planner", "plan")
        if "plan" in patch:
            if patch["role_calls"] + 3 > self.limits.max_role_calls:
                return self.stopped(
                    WorkflowStopped("role_budget_exhausted"),
                    role_calls=patch["role_calls"],
                    role_trace=patch["role_trace"],
                )
            requests = patch["plan"]["tool_requests"]
            if len(requests) > self.limits.max_tool_calls:
                return self.stopped(
                    WorkflowStopped("tool_budget_exhausted"),
                    **{k: patch[k] for k in ("role_calls", "role_trace")},
                )
            patch["pending_requests"] = requests
        return patch

    async def collect(
        self, state: ResearchState, branch: Literal["external", "knowledge"]
    ) -> dict[str, Any]:
        data = self.checked(state)
        requests = tuple(
            r
            for r in REQUESTS.validate_python(data.get("pending_requests", []))
            if (r.tool == "retrieve_knowledge") == (branch == "knowledge")
        )
        try:
            timeout = self.guard(data)
            async with asyncio.timeout(timeout):
                batch = EvidenceBatch.model_validate(
                    await self.tools.collect(requests, research_round=data["research_round"])
                )
            self.guard(data)
        except TimeoutError:
            return {
                f"{branch}_errors": [
                    ResearchError(
                        request_id=r.id, category="timeout", message="Research branch timed out."
                    ).model_dump(mode="json")
                    for r in requests
                ],
                f"{branch}_tool_calls": len(requests),
            }
        except WorkflowStopped:
            return {f"{branch}_tool_calls": 0}
        for error in batch.errors:
            if error.request_id is not None and error.request_id not in {r.id for r in requests}:
                raise ValueError("Tool error references another branch's request")
        references = {r.id for r in batch.references}
        if any(e.source_id not in references for e in batch.evidence):
            raise ValueError("Collected evidence lacks a source reference")
        collected: EvidenceMap = {}
        for item in batch.evidence:
            collected = merge_evidence(collected, {str(item.id): item.model_dump(mode="json")})
        return {
            f"{branch}_evidence": collected,
            f"{branch}_references": [r.model_dump(mode="json") for r in batch.references],
            f"{branch}_errors": [e.model_dump(mode="json") for e in batch.errors],
            f"{branch}_tool_calls": len(requests),
        }

    async def external(self, state: ResearchState) -> dict[str, Any]:
        return await self.collect(state, "external")

    async def knowledge(self, state: ResearchState) -> dict[str, Any]:
        return await self.collect(state, "knowledge")

    async def join(self, state: ResearchState) -> dict[str, Any]:
        data = self.checked(state)
        try:
            self.guard(data)
        except WorkflowStopped as exc:
            return self.stopped(exc)
        evidence = merge_evidence(
            data.get("evidence", {}),
            merge_evidence(data.get("external_evidence", {}), data.get("knowledge_evidence", {})),
        )
        references: dict[str, dict[str, Any]] = {}
        for reference in [
            *data.get("references", []),
            *data.get("external_references", []),
            *data.get("knowledge_references", []),
        ]:
            identity = reference["id"]
            if identity in references and references[identity] != reference:
                raise ValueError("Conflicting source references")
            references[identity] = reference
        errors = {
            str(e.get("request_id")) + e["category"]: e
            for e in [
                *data.get("research_errors", []),
                *data.get("external_errors", []),
                *data.get("knowledge_errors", []),
            ]
        }
        patch = {
            "evidence": evidence,
            "references": [references[k] for k in sorted(references)],
            "research_errors": [errors[k] for k in sorted(errors)],
            "tool_calls": data["tool_calls"]
            + data.get("external_tool_calls", 0)
            + data.get("knowledge_tool_calls", 0),
        }
        self.checked({**data, **patch})
        return patch

    async def analysis(self, state: ResearchState) -> dict[str, Any]:
        patch = await self.model_step(state, "analysis", "analysis")
        if "analysis" in patch:
            evidence = self.checked(state).get("evidence", {})
            analysis = Analysis.model_validate(patch["analysis"])
            if any(
                str(identity) not in evidence
                for claim in analysis.claims
                for identity in claim.evidence_ids
            ):
                return self.stopped(
                    WorkflowStopped("invalid_analysis_citation"),
                    role_calls=patch["role_calls"],
                    role_trace=patch["role_trace"],
                )
        return patch

    async def verification(self, state: ResearchState) -> dict[str, Any]:
        patch = await self.model_step(state, "verification", "verification")
        if "verification" not in patch:
            return patch
        data = self.checked(state)
        analysis = Analysis.model_validate(data["analysis"])
        verification = Verification.model_validate(patch["verification"])
        claims = {c.id: c for c in analysis.claims}
        if {a.claim_id for a in verification.assessments} != set(claims) or any(
            not set(a.supporting_evidence_ids) <= set(claims[a.claim_id].evidence_ids)
            for a in verification.assessments
        ):
            return self.stopped(
                WorkflowStopped("invalid_verification_reference"),
                role_calls=patch["role_calls"],
                role_trace=patch["role_trace"],
            )
        unresolved = [
            claims[a.claim_id]
            for a in verification.assessments
            if a.status != "supported" and claims[a.claim_id].kind == "fact"
        ]
        coverage = (
            "insufficient_evidence"
            if not any(c.kind == "fact" for c in analysis.claims)
            or any(c.critical for c in unresolved)
            else "partial"
            if unresolved or data.get("research_errors") or verification.coverage_gaps
            else "complete"
        )
        patch["coverage"] = coverage
        return patch

    async def repair(self, state: ResearchState) -> dict[str, Any]:
        data = self.checked(state)
        try:
            self.guard(data)
        except WorkflowStopped as exc:
            return self.stopped(exc)
        requests = data["verification"]["follow_up_requests"]
        if data["tool_calls"] + len(requests) > self.limits.max_tool_calls:
            return self.stopped(WorkflowStopped("tool_budget_exhausted"))
        patch = {"research_round": data["research_round"] + 1, "pending_requests": requests}
        self.checked({**data, **patch})
        return patch

    async def synthesis(self, state: ResearchState) -> dict[str, Any]:
        return await self.model_step(state, "synthesis", "report")

    async def validate_report(self, state: ResearchState) -> dict[str, Any]:
        data = self.checked(state)
        try:
            timeout = self.guard(data)
            report = DecisionBrief.model_validate(data["report"])
            if (
                report.analysis.model_dump(mode="json") != data["analysis"]
                or report.verification.model_dump(mode="json") != data["verification"]
                or report.coverage != data["coverage"]
                or report.usage.model_dump(mode="json") != data["budget_snapshot"]
                or report.as_of.isoformat() != datetime.fromisoformat(data["as_of"]).isoformat()
            ):
                raise ValueError("Report changed verified artifacts")
            if [e.model_dump(mode="json") for e in report.evidence] != list(
                data.get("evidence", {}).values()
            ) or [r.model_dump(mode="json") for r in report.references] != data.get(
                "references", []
            ):
                raise ValueError("Report changed evidence provenance")
            async with asyncio.timeout(timeout):
                snapshots = await self.tools.snapshots(tuple(r.id for r in report.references))
            report.validate_source_snapshots(snapshots)
            self.guard(data)
            return {"status": "awaiting_review"}
        except WorkflowStopped as exc:
            return self.stopped(exc)
        except TimeoutError:
            return self.stopped(WorkflowStopped("snapshot_timeout"))
        except ValueError:
            return self.stopped(WorkflowStopped("invalid_report_provenance"))

    @staticmethod
    def running(state: ResearchState) -> bool:
        return state.get("status") == "running"

    async def continue_to_plan(self, state: ResearchState) -> Literal["planner", "end"]:
        return "planner" if self.running(state) else "end"

    async def collect_or_end(
        self, state: ResearchState
    ) -> list[Literal["external", "knowledge", "end"]]:
        return ["external", "knowledge"] if self.running(state) else ["end"]

    async def continue_to_analysis(self, state: ResearchState) -> Literal["analysis", "end"]:
        return "analysis" if self.running(state) else "end"

    async def continue_to_verification(
        self, state: ResearchState
    ) -> Literal["verification", "end"]:
        return "verification" if self.running(state) else "end"

    async def after_verification(
        self, state: ResearchState
    ) -> Literal["repair", "synthesis", "end"]:
        if not self.running(state):
            return "end"
        data = self.checked(state)
        if (
            data["verification"]["follow_up_requests"]
            and data.get("coverage") != "complete"
            and data["research_round"] < self.limits.max_research_rounds
            and data["tool_calls"] + len(data["verification"]["follow_up_requests"])
            <= self.limits.max_tool_calls
            and data["role_calls"] + 3 <= self.limits.max_role_calls
        ):
            return "repair"
        return "synthesis"

    async def continue_to_validation(self, state: ResearchState) -> Literal["validate", "end"]:
        return "validate" if self.running(state) else "end"
