"""Deterministic offline acceptance matrix; no settings, database or network clients."""

import argparse
import asyncio
import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from langgraph.checkpoint.memory import InMemorySaver

from decisionflow.domain.research import DecisionBrief
from decisionflow.workflow.contracts import ExecutionScope, Scenario
from decisionflow.workflow.graph import ResearchWorkflow
from decisionflow.workflow.mock import MockResearchRoles, MockResearchTools, fixture_id


@dataclass(frozen=True)
class Expectation:
    coverage: str
    decision: str
    assessment: str
    evidence: int
    role_calls: int = 4
    tool_calls: int = 2
    research_round: int = 0


EXPECTATIONS: dict[Scenario, Expectation] = {
    "complete": Expectation("complete", "recommend", "supported", 1),
    "partial": Expectation("partial", "recommend", "supported", 1),
    "contradictory": Expectation("insufficient_evidence", "abstain", "contradicted", 2),
    "insufficient": Expectation("insufficient_evidence", "abstain", "unsupported", 0),
    "repair": Expectation("complete", "recommend", "supported", 1, 6, 3, 1),
}


def assess(scenario: Scenario, result: Mapping[str, Any]) -> dict[str, Any]:
    """Check labeled outcomes independently of mock-role implementation.

    This checks orchestration/provenance contracts, never real semantic accuracy.
    Source excerpt occurrence is checked separately against tool/DB snapshots.
    """
    expected = EXPECTATIONS[scenario]
    report = DecisionBrief.model_validate(result["report"])
    checks = {
        "report_ready": result["status"] == "awaiting_review",
        "coverage": report.coverage == expected.coverage,
        "decision": report.decision.kind == expected.decision,
        "assessment": len(report.verification.assessments) == 1
        and report.verification.assessments[0].status == expected.assessment,
        "evidence": len(report.evidence) == len(report.references) == expected.evidence,
        "role_calls": result["role_calls"] == expected.role_calls,
        "tool_calls": result["tool_calls"] == expected.tool_calls,
        "research_round": result["research_round"] == expected.research_round,
        "synthetic_scope": "synthetic" in report.scope.lower(),
        "partial_limitation": scenario != "partial"
        or any("unavailable" in limitation for limitation in report.limitations),
    }
    failed = [name for name, passed in checks.items() if not passed]
    if failed:
        raise ValueError(f"{scenario} failed acceptance checks: {', '.join(failed)}")
    return {
        "scenario": scenario,
        "passed": True,
        "coverage": report.coverage,
        "decision": report.decision.kind,
        "evidence": len(report.evidence),
        "role_calls": result["role_calls"],
        "tool_calls": result["tool_calls"],
        "research_round": result["research_round"],
        "checks": len(checks),
    }


async def evaluate() -> tuple[dict[str, Any], dict[Scenario, dict[str, Any]]]:
    cases: list[dict[str, Any]] = []
    reports: dict[Scenario, dict[str, Any]] = {}
    for scenario in EXPECTATIONS:
        tools = MockResearchTools(scenario)
        workflow = ResearchWorkflow(
            ExecutionScope(
                project_id=fixture_id("evaluation-project"),
                thread_id=fixture_id("evaluation-thread"),
                run_id=fixture_id(f"evaluation-{scenario}"),
            ),
            "Compare the synthetic options",
            MockResearchRoles(scenario),
            tools,
            checkpointer=InMemorySaver(),
            clock=lambda: datetime.fromisoformat("2026-11-21T00:00:00+00:00"),
        )
        result = await workflow.run()
        report = DecisionBrief.model_validate(result["report"])
        report.validate_source_snapshots(
            await tools.snapshots(tuple(r.id for r in report.references))
        )
        cases.append(assess(scenario, result))
        reports[scenario] = report.model_dump(mode="json")
    return {
        "suite": "phase2-synthetic-v1",
        "passed": True,
        "cases": cases,
        "semantic_accuracy_measured": False,
        "live_requests": 0,
    }, reports


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, help="Write reproducible sample JSON reports")
    args = parser.parse_args()
    try:
        summary, reports = asyncio.run(evaluate())
        if args.output_dir is not None:
            args.output_dir.mkdir(parents=True, exist_ok=True)
            for scenario, report in reports.items():
                (args.output_dir / f"{scenario}.json").write_text(
                    json.dumps(report, indent=2) + "\n", encoding="utf-8"
                )
    except Exception:
        parser.exit(1, "Evaluation failed; run the evaluation tests for diagnostics.\n")
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
