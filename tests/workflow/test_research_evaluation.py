"""Acceptance labels catch outcome regressions; sample artifacts are reproducible."""

import json
from copy import deepcopy
from pathlib import Path

import pytest

from decisionflow.workflow.evaluation import assess, evaluate

ROOT = Path(__file__).resolve().parents[2]


async def test_offline_matrix_and_checked_in_sample_reports():
    summary, reports = await evaluate()
    assert summary["passed"] and len(summary["cases"]) == 5
    assert summary["semantic_accuracy_measured"] is False
    for scenario, report in reports.items():
        stored = json.loads((ROOT / "docs/examples/reports" / f"{scenario}.json").read_text())
        assert stored == report
        assert report["usage"]["physical_attempts"] == 0
        assert report["usage"]["actual_input_tokens"] is None


async def test_acceptance_labels_reject_plausible_but_wrong_scenario():
    _, reports = await evaluate()
    wrong = {
        "status": "awaiting_review",
        "report": reports["complete"],
        "role_calls": 4,
        "tool_calls": 2,
        "research_round": 0,
    }
    with pytest.raises(ValueError, match="coverage, decision, assessment, evidence"):
        assess("insufficient", wrong)


async def test_acceptance_rejects_unbounded_repair_counts():
    _, reports = await evaluate()
    wrong = {
        "status": "awaiting_review",
        "report": deepcopy(reports["repair"]),
        "role_calls": 8,
        "tool_calls": 4,
        "research_round": 2,
    }
    with pytest.raises(ValueError, match="role_calls, tool_calls, research_round"):
        assess("repair", wrong)
