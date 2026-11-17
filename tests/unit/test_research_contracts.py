"""Report consistency, provenance, abstention, and bounded JSON state."""

import copy
import json
from itertools import permutations
from uuid import UUID

import pytest
from pydantic import ValidationError

from decisionflow.domain.research import DecisionBrief, EvidenceRef, ResearchPlan
from decisionflow.workflow.state import merge_evidence, validate_state


def identity(number: int) -> str:
    return str(UUID(int=number))


def evidence(number: int = 1) -> dict:
    return {
        "id": identity(number),
        "source_id": identity(2),
        "excerpt": "  Exact excerpt.\n",
        "locator": "Overview",
        "retrieved_at": "2026-11-17T00:00:00Z",
        "relevance": 0.9,
    }


def brief() -> dict:
    return {
        "question": "Which option meets the requirements?",
        "scope": "Synthetic fixture only",
        "as_of": "2026-11-17T00:00:00Z",
        "executive_summary": "Option A is supported by the supplied evidence.",
        "analysis": {
            "criteria": ["Meets the requirement"],
            "alternatives": [{"id": identity(3), "name": "Option A", "feasibility": "Feasible"}],
            "claims": [
                {
                    "id": identity(4),
                    "kind": "fact",
                    "critical": True,
                    "text": "The documented feature exists.",
                    "evidence_ids": [identity(1)],
                }
            ],
            "proposed_alternative_id": identity(3),
        },
        "verification": {
            "assessments": [
                {
                    "claim_id": identity(4),
                    "status": "supported",
                    "rationale": "The excerpt supports the feature claim.",
                    "supporting_evidence_ids": [identity(1)],
                }
            ]
        },
        "evidence": [evidence()],
        "references": [
            {"id": identity(2), "title": "Synthetic source", "url": "https://example.com/docs"}
        ],
        "coverage": "complete",
        "decision": {
            "kind": "recommend",
            "alternative_id": identity(3),
            "premise_ids": [identity(4)],
            "rationale": "Meets the criterion.",
        },
        "usage": {
            "physical_attempts": 4,
            "reserved_input_tokens": 8000,
            "reserved_output_tokens": 10000,
        },
    }


def state() -> dict:
    return {
        "schema_version": 1,
        "prompt_version": "research-v1",
        "project_id": identity(10),
        "thread_id": identity(11),
        "run_id": identity(12),
        "question": brief()["question"],
    }


def test_brief_roundtrip_and_exact_excerpt() -> None:
    report = DecisionBrief.model_validate(brief())
    assert report.evidence[0].excerpt == "  Exact excerpt.\n"
    assert report.usage.actual_input_tokens is None
    assert DecisionBrief.model_validate_json(report.model_dump_json()) == report
    report.validate_source_snapshots({UUID(identity(2)): "Heading\n  Exact excerpt.\nMore content"})
    with pytest.raises(ValueError, match="stored source"):
        report.validate_source_snapshots({UUID(identity(2)): "Exact excerpt."})
    with pytest.raises(ValueError, match="stored source"):
        report.validate_source_snapshots({})


@pytest.mark.parametrize("status", ["unsupported", "contradicted", "uncertain"])
def test_critical_unresolved_facts_force_abstention(status: str) -> None:
    data = brief()
    data["verification"]["assessments"][0]["status"] = status
    with pytest.raises(ValidationError):
        DecisionBrief.model_validate(data)
    data["coverage"] = "insufficient_evidence"
    with pytest.raises(ValidationError, match="abstention"):
        DecisionBrief.model_validate(data)
    data["decision"] = {"kind": "abstain", "reason": "Critical premise is unresolved."}
    assert DecisionBrief.model_validate(data).decision.kind == "abstain"


@pytest.mark.parametrize(
    "broken",
    [
        "claim_citation",
        "source_reference",
        "assessment",
        "assessment_citation",
        "premise",
        "alternative",
        "duplicate_evidence",
        "duplicate_claim",
    ],
)
def test_report_rejects_dangling_or_duplicate_references(broken: str) -> None:
    data = brief()
    if broken == "claim_citation":
        data["analysis"]["claims"][0]["evidence_ids"] = [identity(999)]
    elif broken == "source_reference":
        data["references"] = []
    elif broken == "assessment":
        data["verification"]["assessments"] = []
    elif broken == "assessment_citation":
        data["verification"]["assessments"][0]["supporting_evidence_ids"] = [identity(999)]
    elif broken == "premise":
        data["decision"]["premise_ids"] = [identity(999)]
    elif broken == "alternative":
        data["decision"]["alternative_id"] = identity(999)
    elif broken == "duplicate_evidence":
        data["evidence"] *= 2
    else:
        data["analysis"]["claims"] *= 2
    with pytest.raises(ValidationError):
        DecisionBrief.model_validate(data)


def test_citation_presence_does_not_override_semantic_assessment() -> None:
    data = brief()
    data["analysis"]["claims"][0]["critical"] = False
    data["verification"]["assessments"][0]["status"] = "uncertain"
    data["coverage"] = "partial"
    with pytest.raises(ValidationError, match="premises"):
        DecisionBrief.model_validate(data)
    data["decision"] = {"kind": "abstain", "reason": "Citation alone does not establish support."}
    assert DecisionBrief.model_validate(data).coverage == "partial"


@pytest.mark.parametrize("case", ["cycle", "dangling", "self", "duplicate"])
def test_ticket_dependency_validation(case: str) -> None:
    data = brief()
    ticket = {
        "id": identity(20),
        "title": "Implement",
        "body": "Local proposal only",
        "acceptance_criteria": ["Reviewed"],
        "dependency_ids": [],
    }
    second = {**ticket, "id": identity(21)}
    data["proposed_tickets"] = [ticket, second]
    if case == "cycle":
        ticket["dependency_ids"] = [identity(21)]
        second["dependency_ids"] = [identity(20)]
    elif case == "dangling":
        ticket["dependency_ids"] = [identity(99)]
    elif case == "self":
        ticket["dependency_ids"] = [identity(20)]
    else:
        second["id"] = identity(20)
    with pytest.raises(ValidationError):
        DecisionBrief.model_validate(data)


@pytest.mark.parametrize(
    "url", ["http://example.com", "file:///etc/passwd", "https://user:password@example.com"]
)
def test_plan_disallows_credentials_and_unsupported_schemes(url: str) -> None:
    with pytest.raises(ValidationError):
        ResearchPlan.model_validate(
            {
                "objectives": ["Research"],
                "alternatives": ["A"],
                "completion_criteria": ["Evidence sufficient"],
                "tool_requests": [{"id": identity(1), "tool": "fetch_url", "url": url}],
            }
        )


def test_plan_tool_allowlist_and_request_limit() -> None:
    base = {
        "objectives": ["Research"],
        "alternatives": ["A"],
        "completion_criteria": ["Evidence sufficient"],
    }
    request = {"id": identity(1), "tool": "retrieve_knowledge", "query": "Local evidence"}
    assert (
        ResearchPlan.model_validate({**base, "tool_requests": [request]}).tool_requests[0].tool
        == "retrieve_knowledge"
    )
    for requests in (
        [{**request, "tool": "execute_python"}],
        [request] * 2,
        [{**request, "id": identity(i)} for i in range(9)],
    ):
        with pytest.raises(ValidationError):
            ResearchPlan.model_validate({**base, "tool_requests": requests})


@pytest.mark.parametrize(
    "field,value",
    [
        ("relevance", float("nan")),
        ("relevance", 1.1),
        ("excerpt", " "),
        ("excerpt", "x" * 1201),
        ("retrieved_at", "2026-11-17T00:00:00"),
    ],
)
def test_evidence_bounds(field: str, value: object) -> None:
    with pytest.raises(ValidationError):
        EvidenceRef.model_validate({**evidence(), field: value})


def test_merge_is_stable_commutative_and_idempotent() -> None:
    branches = [{identity(i): evidence(i)} for i in (5, 1, 3)]
    original = copy.deepcopy(branches)
    expected = merge_evidence(merge_evidence(branches[0], branches[1]), branches[2])
    for order in permutations(branches):
        assert merge_evidence(merge_evidence(order[0], order[1]), order[2]) == expected
    assert list(expected) == sorted(expected)
    assert merge_evidence(expected, expected) == expected
    assert branches == original


def test_merge_rejects_conflicts_key_mismatches_and_overflow() -> None:
    first = {identity(1): evidence()}
    with pytest.raises(ValueError, match="Conflicting"):
        merge_evidence(first, {identity(1): {**evidence(), "excerpt": "Changed"}})
    with pytest.raises(ValueError, match="keys"):
        merge_evidence({}, {identity(99): evidence()})
    with pytest.raises(ValueError, match="limit"):
        merge_evidence({}, {identity(i): evidence(i) for i in range(65)})


def test_state_is_json_serializable_and_scope_is_required() -> None:
    data = {**state(), "report": brief(), "evidence": {identity(1): evidence()}}
    result = validate_state(data)
    assert json.loads(json.dumps(result)) == result
    assert result["run_id"] == identity(12)
    assert isinstance(result["report"], dict)
    for key in ("project_id", "run_id", "thread_id", "question"):
        missing = state()
        del missing[key]
        with pytest.raises(ValidationError):
            validate_state(missing)


def test_state_rejects_extra_objects_and_scope_mismatch() -> None:
    with pytest.raises(ValidationError):
        validate_state({**state(), "database": object()})
    with pytest.raises(ValueError, match="scope"):
        validate_state({**state(), "run_id": "not-a-uuid"})
    with pytest.raises(ValueError, match="question"):
        validate_state({**state(), "question": "Different question", "report": brief()})


def test_state_bounds_total_serialized_size() -> None:
    channel = {identity(i): {**evidence(i), "excerpt": "x" * 1200} for i in range(64)}
    with pytest.raises(ValueError, match="byte budget"):
        validate_state(
            {
                **state(),
                "external_evidence": channel,
                "knowledge_evidence": channel,
                "evidence": channel,
            }
        )


@pytest.mark.parametrize("status", ["unsupported", "contradicted", "uncertain"])
def test_insufficient_evidence_brief_can_explicitly_abstain(status: str) -> None:
    data = brief()
    data["verification"]["assessments"][0]["status"] = status
    data["coverage"] = "insufficient_evidence"
    data["decision"] = {"kind": "abstain", "reason": "The critical premise is unresolved."}
    assert DecisionBrief.model_validate(data).decision.kind == "abstain"


@pytest.mark.parametrize(
    "case",
    [
        "citation",
        "source",
        "assessment",
        "premise",
        "alternative",
        "duplicate_citation",
        "duplicate_assessment",
        "duplicate_evidence",
    ],
)
def test_report_rejects_broken_or_ambiguous_references(case: str) -> None:
    data = brief()
    if case == "citation":
        data["analysis"]["claims"][0]["evidence_ids"] = [identity(99)]
    elif case == "source":
        data["references"] = []
    elif case == "assessment":
        data["verification"]["assessments"] = []
    elif case == "premise":
        data["decision"]["premise_ids"] = [identity(99)]
    elif case == "alternative":
        data["decision"]["alternative_id"] = identity(99)
    elif case == "duplicate_citation":
        data["analysis"]["claims"][0]["evidence_ids"] *= 2
    elif case == "duplicate_assessment":
        data["verification"]["assessments"] *= 2
    else:
        data["evidence"] *= 2
    with pytest.raises(ValidationError):
        DecisionBrief.model_validate(data)


def test_state_cannot_change_expected_execution_scope() -> None:
    initial = state()
    scope = {key: initial[key] for key in ("project_id", "thread_id", "run_id")}
    assert validate_state(initial, expected_scope=scope)["run_id"] == initial["run_id"]
    with pytest.raises(ValueError, match="cannot change"):
        validate_state({**initial, "project_id": identity(99)}, expected_scope=scope)
