"""Synthetic fixtures, not research or model inference. Never opens a network client."""

from collections.abc import Mapping
from datetime import datetime
from uuid import NAMESPACE_URL, UUID, uuid5

from pydantic import JsonValue

from decisionflow.domain.research import (
    Analysis,
    ClaimAssessment,
    EvidenceRef,
    ResearchError,
    SourceReference,
    ToolRequest,
    Verification,
)
from decisionflow.workflow.contracts import EvidenceBatch, Role, Scenario


def fixture_id(name: str) -> UUID:
    return uuid5(NAMESPACE_URL, f"decisionflow:synthetic:{name}")


class MockResearchTools:
    def __init__(self, scenario: Scenario = "complete") -> None:
        self.scenario = scenario
        self.source_id = fixture_id("source")
        self.calls: list[tuple[str, ...]] = []
        self.text = "Synthetic fixture: Option A satisfies the required feature."
        self.conflicting_text = "Synthetic fixture: Option A does not satisfy the required feature."

    async def collect(
        self, requests: tuple[ToolRequest, ...], *, research_round: int
    ) -> EvidenceBatch:
        self.calls.append(tuple(request.tool for request in requests))
        if not requests:
            return EvidenceBatch()
        if all(request.tool == "retrieve_knowledge" for request in requests):
            if self.scenario == "partial":
                return EvidenceBatch(
                    errors=(
                        ResearchError(
                            request_id=requests[0].id,
                            category="source_unavailable",
                            message="The synthetic knowledge branch is unavailable.",
                        ),
                    )
                )
            return EvidenceBatch()  # Real project knowledge arrives in Phase 3.
        if self.scenario == "insufficient" or (self.scenario == "repair" and research_round == 0):
            return EvidenceBatch()
        evidence = EvidenceRef(
            id=fixture_id("evidence"),
            source_id=self.source_id,
            excerpt=self.text,
            locator="Synthetic fixture",
            retrieved_at=datetime.fromisoformat("2026-11-18T00:00:00+00:00"),
            relevance=1,
        )
        reference = SourceReference(
            id=self.source_id, title="Synthetic fixture", url="https://example.com/fixture"
        )
        if self.scenario == "contradictory":
            opposite = EvidenceRef(
                id=fixture_id("conflicting-evidence"),
                source_id=fixture_id("conflicting-source"),
                excerpt=self.conflicting_text,
                locator="Conflicting synthetic fixture",
                retrieved_at=evidence.retrieved_at,
                relevance=1,
            )
            opposing_source = SourceReference(
                id=opposite.source_id,
                title="Conflicting synthetic fixture",
                url="https://example.com/conflicting-fixture",
            )
            return EvidenceBatch(
                evidence=(evidence, opposite), references=(reference, opposing_source)
            )
        return EvidenceBatch(evidence=(evidence,), references=(reference,))

    async def snapshots(self, source_ids: tuple[UUID, ...]) -> Mapping[UUID, str]:
        texts = {self.source_id: self.text, fixture_id("conflicting-source"): self.conflicting_text}
        return {identity: texts[identity] for identity in source_ids if identity in texts}


class MockResearchRoles:
    def __init__(self, scenario: Scenario = "complete") -> None:
        self.scenario = scenario
        self.calls: list[tuple[Role, bool]] = []

    async def invoke(
        self, role: Role, context: Mapping[str, JsonValue], *, repair: bool = False
    ) -> object:
        self.calls.append((role, repair))
        if role == "planner":
            return {
                "objectives": ["Compare the synthetic options"],
                "alternatives": ["Option A", "Option B"],
                "completion_criteria": ["A cited critical feature claim is assessed"],
                "tool_requests": [
                    {
                        "id": str(fixture_id("external-request")),
                        "tool": "fetch_url",
                        "url": "https://example.com/fixture",
                    },
                    {
                        "id": str(fixture_id("knowledge-request")),
                        "tool": "retrieve_knowledge",
                        "query": "Synthetic feature",
                    },
                ],
            }
        if role == "analysis":
            evidence = context.get("evidence", {})
            identifiers = list(evidence) if isinstance(evidence, dict) else []
            return {
                "criteria": ["Required feature"],
                "alternatives": [
                    {
                        "id": str(fixture_id("option-a")),
                        "name": "Option A",
                        "feasibility": "Synthetic feasible option",
                    },
                    {
                        "id": str(fixture_id("option-b")),
                        "name": "Option B",
                        "feasibility": "Not evaluated in this fixture",
                    },
                ],
                "claims": [
                    {
                        "id": str(fixture_id("claim")),
                        "text": "Option A satisfies the required feature.",
                        "kind": "fact",
                        "critical": True,
                        "evidence_ids": identifiers,
                    }
                ],
                "proposed_alternative_id": str(fixture_id("option-a")),
            }
        if role == "verification":
            analysis = Analysis.model_validate(context["analysis"])
            assessments = []
            for claim in analysis.claims:
                status = (
                    "contradicted"
                    if self.scenario == "contradictory"
                    else "supported"
                    if claim.evidence_ids
                    else "unsupported"
                )
                assessments.append(
                    ClaimAssessment(
                        claim_id=claim.id,
                        status=status,
                        rationale="Synthetic semantic assessment; not an independent fact check.",
                        supporting_evidence_ids=claim.evidence_ids if status == "supported" else (),
                    )
                )
            follow_up = (
                [
                    {
                        "id": str(fixture_id("repair-request")),
                        "tool": "fetch_url",
                        "url": "https://example.com/fixture",
                    }
                ]
                if self.scenario == "repair" and context.get("research_round", 0) == 0
                else []
            )
            return {
                "assessments": [a.model_dump(mode="json") for a in assessments],
                "follow_up_requests": follow_up,
            }
        analysis = Analysis.model_validate(context["analysis"])
        verification = Verification.model_validate(context["verification"])
        coverage = context["coverage"]
        decision: dict[str, JsonValue] = {
            "kind": "abstain",
            "reason": "The critical synthetic premise is unresolved.",
        }
        if coverage != "insufficient_evidence":
            decision = {
                "kind": "recommend",
                "alternative_id": str(fixture_id("option-a")),
                "premise_ids": [str(fixture_id("claim"))],
                "rationale": "The synthetic feature criterion is supported.",
            }
        evidence = context.get("evidence", {})
        errors = context.get("research_errors", [])
        error_messages = (
            [str(e["message"]) for e in errors if isinstance(e, dict)]
            if isinstance(errors, list)
            else []
        )
        references = context.get("references", [])
        project_evidence = isinstance(references, list) and any(
            isinstance(ref, dict) and ref.get("document_id") for ref in references
        )
        proposed_tickets: list[JsonValue] = []
        if decision["kind"] == "recommend":
            proposed_tickets.append(
                {
                    "id": str(fixture_id("ticket-option-a")),
                    "title": "Validate synthetic Option A",
                    "body": "Synthetic local draft for testing the approved-action workflow.",
                    "acceptance_criteria": ["Record the synthetic feature check result."],
                    "dependency_ids": [],
                }
            )
        return {
            "question": context["question"],
            "scope": "Synthetic assessment of project evidence; not independent fact checking."
            if project_evidence
            else "Offline synthetic fixture; no research was performed.",
            "as_of": context["as_of"],
            "executive_summary": (
                f"Synthetic decision brief revision {context['report_revision']} "
                "for workflow validation."
                if context.get("revision_feedback")
                else "Synthetic decision brief for workflow validation."
            ),
            "analysis": analysis.model_dump(mode="json"),
            "verification": verification.model_dump(mode="json"),
            "evidence": list(evidence.values()) if isinstance(evidence, dict) else [],
            "references": context.get("references", []),
            "coverage": coverage,
            "decision": decision,
            "limitations": [
                "Synthetic semantic assessment; project text remains untrusted."
                if project_evidence
                else "Synthetic data only; no live research or model inference.",
                *error_messages,
            ],
            "proposed_tickets": proposed_tickets,
            "usage": context["budget_snapshot"],
        }
