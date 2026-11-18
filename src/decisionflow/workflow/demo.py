"""Run a synthetic research graph without a database, API key, or network access."""

import argparse
import asyncio
import json
from typing import cast
from uuid import uuid4

from langgraph.checkpoint.memory import InMemorySaver

from decisionflow.workflow.contracts import ExecutionScope, Scenario
from decisionflow.workflow.graph import ResearchWorkflow
from decisionflow.workflow.mock import MockResearchRoles, MockResearchTools


async def demonstrate(scenario: Scenario) -> dict[str, object]:
    scope = ExecutionScope(project_id=uuid4(), thread_id=uuid4(), run_id=uuid4())
    workflow = ResearchWorkflow(
        scope,
        "Compare the synthetic options",
        MockResearchRoles(scenario),
        MockResearchTools(scenario),
        checkpointer=InMemorySaver(),
    )
    result = await workflow.run()
    return {
        key: result[key]
        for key in ("status", "role_calls", "tool_calls", "research_round", "report")
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--scenario",
        choices=("complete", "partial", "repair", "contradictory", "insufficient"),
        default="complete",
    )
    args = parser.parse_args()
    try:
        result = asyncio.run(demonstrate(cast(Scenario, args.scenario)))
    except Exception:
        parser.exit(1, "Synthetic graph failed; run the workflow tests for diagnostics.\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
