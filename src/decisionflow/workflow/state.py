"""Bounded JSON checkpoint state and deterministic evidence merging."""

import json
from collections.abc import Mapping
from typing import Annotated, Literal, Required, TypedDict
from uuid import UUID

from pydantic import (
    AwareDatetime,
    ConfigDict,
    Field,
    JsonValue,
    StringConstraints,
    TypeAdapter,
    with_config,
)

from decisionflow.domain.research import (
    Analysis,
    DecisionBrief,
    EvidenceRef,
    Question,
    ResearchError,
    ResearchPlan,
    SourceReference,
    ToolRequest,
    UsageSummary,
    Verification,
)
from decisionflow.workflow.contracts import WorkflowLimits

type EvidenceMap = dict[str, dict[str, JsonValue]]
MAX_EVIDENCE = 64
MAX_STATE_BYTES = 200_000


def merge_evidence(left: EvidenceMap, right: EvidenceMap) -> EvidenceMap:
    """Identical IDs deduplicate; conflicting content never silently overwrites evidence."""
    merged: EvidenceMap = {}
    for items in (left, right):
        for identity, payload in items.items():
            evidence = EvidenceRef.model_validate(payload)
            if identity != str(evidence.id):
                raise ValueError("Evidence keys must match their canonical identifier")
            canonical = evidence.model_dump(mode="json")
            if identity in merged and merged[identity] != canonical:
                raise ValueError("Conflicting evidence for the same identifier")
            merged[identity] = canonical
    if len(merged) > MAX_EVIDENCE:
        raise ValueError("Evidence limit exceeded")
    return {key: merged[key] for key in sorted(merged)}


@with_config(ConfigDict(extra="forbid", hide_input_in_errors=True))
class ResearchState(TypedDict, total=False):
    schema_version: Required[Literal[1]]
    prompt_version: Required[Annotated[str, StringConstraints(min_length=1, max_length=40)]]
    question: Required[Question]
    project_id: Required[str]
    thread_id: Required[str]
    run_id: Required[str]
    execution_limits: WorkflowLimits
    as_of: AwareDatetime
    deadline_at: AwareDatetime
    role_calls: Annotated[int, Field(ge=0, le=100)]
    role_trace: Annotated[list[str], Field(max_length=100)]
    tool_calls: Annotated[int, Field(ge=0, le=32)]
    pending_requests: Annotated[tuple[ToolRequest, ...], Field(max_length=8)]
    external_tool_calls: Annotated[int, Field(ge=0, le=8)]
    knowledge_tool_calls: Annotated[int, Field(ge=0, le=8)]
    external_references: Annotated[list[SourceReference], Field(max_length=32)]
    knowledge_references: Annotated[list[SourceReference], Field(max_length=32)]
    references: Annotated[list[SourceReference], Field(max_length=32)]
    coverage: Literal["complete", "partial", "insufficient_evidence"]
    plan: ResearchPlan
    external_evidence: Annotated[EvidenceMap, merge_evidence]
    knowledge_evidence: Annotated[EvidenceMap, merge_evidence]
    evidence: Annotated[EvidenceMap, merge_evidence]
    external_errors: Annotated[list[ResearchError], Field(max_length=8)]
    knowledge_errors: Annotated[list[ResearchError], Field(max_length=8)]
    research_errors: Annotated[list[ResearchError], Field(max_length=16)]
    analysis: Analysis
    verification: Verification
    report: DecisionBrief
    report_revision: Annotated[int, Field(ge=1, le=101)]
    revision_feedback: Annotated[str, StringConstraints(max_length=1000)]
    budget_snapshot: UsageSummary
    research_round: Literal[0, 1, 2, 3]
    status: Literal[
        "queued",
        "running",
        "paused_quota",
        "awaiting_review",
        "approved",
        "rejected",
        "failed",
        "cancelled",
    ]
    stop_reason: Annotated[str, StringConstraints(min_length=1, max_length=100)]


STATE_ADAPTER = TypeAdapter(ResearchState)


def validate_state(
    payload: object, *, expected_scope: Mapping[str, str] | None = None
) -> dict[str, JsonValue]:
    """Return canonical JSON data; never checkpoint clients, ORM entities, or secrets."""
    state = STATE_ADAPTER.validate_python(payload)
    for value in (state["project_id"], state["thread_id"], state["run_id"]):
        try:
            canonical_id = str(UUID(value))
        except ValueError:
            raise ValueError("Execution scope requires canonical UUID strings") from None
        if canonical_id != value:
            raise ValueError("Execution scope requires canonical UUID strings")
    scope = {
        "project_id": state["project_id"],
        "thread_id": state["thread_id"],
        "run_id": state["run_id"],
    }
    if expected_scope is not None and scope != dict(expected_scope):
        raise ValueError("Execution scope cannot change during a run")
    if "external_evidence" in state:
        state["external_evidence"] = merge_evidence({}, state["external_evidence"])
    if "knowledge_evidence" in state:
        state["knowledge_evidence"] = merge_evidence({}, state["knowledge_evidence"])
    if "evidence" in state:
        state["evidence"] = merge_evidence({}, state["evidence"])
    if "report" in state and state["report"].question != state["question"]:
        raise ValueError("Report question must match the execution question")
    canonical: dict[str, JsonValue] = STATE_ADAPTER.dump_python(state, mode="json")
    encoded = json.dumps(canonical, allow_nan=False, separators=(",", ":")).encode()
    if len(encoded) > MAX_STATE_BYTES:
        raise ValueError("Checkpoint state exceeds its byte budget")
    return canonical
