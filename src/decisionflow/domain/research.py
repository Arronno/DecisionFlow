"""Research contracts and deterministic reference checks, not semantic fact checking."""

from collections.abc import Mapping
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    StringConstraints,
    UrlConstraints,
    model_validator,
)

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
Question = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
HttpsUrl = Annotated[HttpUrl, UrlConstraints(allowed_schemes=["https"], max_length=2048)]


class Contract(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, hide_input_in_errors=True, revalidate_instances="always"
    )


def unique(values: tuple[UUID, ...]) -> None:
    if len(set(values)) != len(values):
        raise ValueError("Duplicate identifiers are unsupported")


class FetchRequest(Contract):
    id: UUID
    tool: Literal["fetch_url"]
    url: HttpsUrl

    @model_validator(mode="after")
    def no_credentials(self) -> Self:
        if self.url.username is not None or self.url.password is not None:
            raise ValueError("URL credentials are unsupported")
        return self


class DiscoveryRequest(Contract):
    id: UUID
    tool: Literal["search_wikipedia"]
    query: Label


class KnowledgeRequest(Contract):
    id: UUID
    tool: Literal["retrieve_knowledge"]
    query: Label


ToolRequest = Annotated[
    FetchRequest | DiscoveryRequest | KnowledgeRequest, Field(discriminator="tool")
]


class ResearchPlan(Contract):
    objectives: tuple[Text, ...] = Field(min_length=1, max_length=6)
    alternatives: tuple[Label, ...] = Field(min_length=1, max_length=6)
    tool_requests: tuple[ToolRequest, ...] = Field(default=(), max_length=8)
    completion_criteria: tuple[Text, ...] = Field(min_length=1, max_length=6)

    @model_validator(mode="after")
    def request_ids(self) -> Self:
        unique(tuple(request.id for request in self.tool_requests))
        return self


class EvidenceRef(Contract):
    id: UUID
    source_id: UUID
    # Keep the original whitespace: excerpts must match their source snapshot exactly.
    excerpt: str = Field(min_length=1, max_length=1200)
    locator: Label
    retrieved_at: AwareDatetime
    relevance: float = Field(ge=0, le=1, allow_inf_nan=False)

    @model_validator(mode="after")
    def meaningful_excerpt(self) -> Self:
        if not self.excerpt.strip():
            raise ValueError("Evidence excerpt cannot be blank")
        return self


class Claim(Contract):
    id: UUID
    text: Text
    kind: Literal["fact", "assumption", "reasoning"]
    critical: bool = False
    evidence_ids: tuple[UUID, ...] = Field(default=(), max_length=8)

    @model_validator(mode="after")
    def citation_ids(self) -> Self:
        unique(self.evidence_ids)
        return self


class Alternative(Contract):
    id: UUID
    name: Label
    pros: tuple[Text, ...] = Field(default=(), max_length=6)
    cons: tuple[Text, ...] = Field(default=(), max_length=6)
    tradeoffs: tuple[Text, ...] = Field(default=(), max_length=6)
    feasibility: Text


class Analysis(Contract):
    criteria: tuple[Text, ...] = Field(min_length=1, max_length=8)
    alternatives: tuple[Alternative, ...] = Field(min_length=1, max_length=6)
    claims: tuple[Claim, ...] = Field(default=(), max_length=32)
    proposed_alternative_id: UUID | None = None

    @model_validator(mode="after")
    def identifiers(self) -> Self:
        unique(tuple(a.id for a in self.alternatives))
        unique(tuple(c.id for c in self.claims))
        if self.proposed_alternative_id is not None and self.proposed_alternative_id not in {
            a.id for a in self.alternatives
        }:
            raise ValueError("Proposed alternative must exist in the analysis")
        return self


class ClaimAssessment(Contract):
    claim_id: UUID
    status: Literal["supported", "unsupported", "contradicted", "uncertain"]
    rationale: Text
    supporting_evidence_ids: tuple[UUID, ...] = Field(default=(), max_length=8)

    @model_validator(mode="after")
    def support_has_references(self) -> Self:
        unique(self.supporting_evidence_ids)
        if self.status == "supported" and not self.supporting_evidence_ids:
            raise ValueError("A supported assessment requires evidence references")
        return self


class Verification(Contract):
    assessments: tuple[ClaimAssessment, ...] = Field(default=(), max_length=32)
    coverage_gaps: tuple[Text, ...] = Field(default=(), max_length=12)
    follow_up_requests: tuple[ToolRequest, ...] = Field(default=(), max_length=8)

    @model_validator(mode="after")
    def identifiers(self) -> Self:
        unique(tuple(a.claim_id for a in self.assessments))
        unique(tuple(r.id for r in self.follow_up_requests))
        return self


class Recommendation(Contract):
    kind: Literal["recommend"]
    alternative_id: UUID
    premise_ids: tuple[UUID, ...] = Field(min_length=1, max_length=16)
    rationale: Text

    @model_validator(mode="after")
    def premise_identifiers(self) -> Self:
        unique(self.premise_ids)
        return self


class Abstention(Contract):
    kind: Literal["abstain"]
    reason: Text


class DraftTicket(Contract):
    id: UUID
    title: Label
    body: Text
    acceptance_criteria: tuple[Text, ...] = Field(min_length=1, max_length=8)
    dependency_ids: tuple[UUID, ...] = Field(default=(), max_length=8)


class ResearchError(Contract):
    request_id: UUID | None = None
    category: Literal[
        "source_unavailable", "unsupported_content", "policy_denied", "invalid_tool", "timeout"
    ]
    message: Label


class UsageSummary(Contract):
    physical_attempts: int = Field(ge=0, le=100)
    reserved_input_tokens: int = Field(ge=0)
    reserved_output_tokens: int = Field(ge=0)
    actual_input_tokens: int | None = Field(default=None, ge=0)
    actual_output_tokens: int | None = Field(default=None, ge=0)


class SourceReference(Contract):
    id: UUID
    title: Label
    url: HttpsUrl | None = None
    document_id: UUID | None = None

    @model_validator(mode="after")
    def source_location(self) -> Self:
        if (self.url is None) == (self.document_id is None):
            raise ValueError("A source requires exactly one URL or document identifier")
        if self.url is not None and (
            self.url.username is not None or self.url.password is not None
        ):
            raise ValueError("URL credentials are unsupported")
        return self


class DecisionBrief(Contract):
    schema_version: Literal[1] = 1
    question: Question
    scope: Text
    as_of: AwareDatetime
    executive_summary: Text
    analysis: Analysis
    verification: Verification
    evidence: tuple[EvidenceRef, ...] = Field(default=(), max_length=64)
    references: tuple[SourceReference, ...] = Field(default=(), max_length=32)
    coverage: Literal["complete", "partial", "insufficient_evidence"]
    decision: Annotated[Recommendation | Abstention, Field(discriminator="kind")]
    risks: tuple[Text, ...] = Field(default=(), max_length=12)
    limitations: tuple[Text, ...] = Field(default=(), max_length=12)
    implementation_steps: tuple[Text, ...] = Field(default=(), max_length=12)
    proposed_tickets: tuple[DraftTicket, ...] = Field(default=(), max_length=12)
    usage: UsageSummary

    @model_validator(mode="after")
    def reference_integrity(self) -> Self:
        unique(tuple(e.id for e in self.evidence))
        unique(tuple(s.id for s in self.references))
        claims = {c.id: c for c in self.analysis.claims}
        evidence = {e.id: e for e in self.evidence}
        sources = {s.id for s in self.references}
        assessments = {a.claim_id: a for a in self.verification.assessments}
        if set(assessments) != set(claims):
            raise ValueError("Every claim requires exactly one assessment")
        if any(e.source_id not in sources for e in self.evidence):
            raise ValueError("Every evidence item requires a source reference")
        for claim in self.analysis.claims:
            if not set(claim.evidence_ids) <= evidence.keys():
                raise ValueError("Claim citations must resolve to evidence")
            if not set(assessments[claim.id].supporting_evidence_ids) <= set(claim.evidence_ids):
                raise ValueError("Assessment support must use that claim's citations")
        unresolved = [
            c
            for c in self.analysis.claims
            if c.kind == "fact" and assessments[c.id].status != "supported"
        ]
        if unresolved and self.coverage == "complete":
            raise ValueError("Unresolved factual claims preclude complete coverage")
        if any(c.critical for c in unresolved) and self.coverage != "insufficient_evidence":
            raise ValueError("Unresolved critical facts require insufficient evidence")
        if self.coverage == "insufficient_evidence" and self.decision.kind != "abstain":
            raise ValueError("Insufficient evidence requires abstention")
        if self.decision.kind == "recommend":
            if self.decision.alternative_id not in {a.id for a in self.analysis.alternatives}:
                raise ValueError("Recommended alternative must exist")
            for identity in self.decision.premise_ids:
                if identity not in claims or assessments[identity].status != "supported":
                    raise ValueError("Recommendation premises must be assessed as supported")
        tickets = {t.id: t for t in self.proposed_tickets}
        unique(tuple(t.id for t in self.proposed_tickets))

        def visit(identity: UUID, path: frozenset[UUID]) -> None:
            if identity in path:
                raise ValueError("Ticket dependencies cannot contain cycles")
            for dependency in tickets[identity].dependency_ids:
                if dependency not in tickets:
                    raise ValueError("Ticket dependencies must resolve within the brief")
                visit(dependency, path | {identity})

        for identity in tickets:
            unique(tickets[identity].dependency_ids)
            visit(identity, frozenset())
        return self

    def validate_source_snapshots(self, snapshots: Mapping[UUID, str]) -> None:
        """Check excerpt occurrence; semantic support and locator accuracy are separate checks."""
        for item in self.evidence:
            source = snapshots.get(item.source_id)
            if source is None or item.excerpt not in source:
                raise ValueError("Evidence excerpt must occur in the stored source snapshot")
