"""Compile and recover the research graph with the real PostgreSQL checkpointer."""

from uuid import uuid4

import pytest

from decisionflow.persistence.checkpoints import checkpoint_saver
from decisionflow.persistence.database import Database
from decisionflow.workflow.contracts import ExecutionScope
from decisionflow.workflow.graph import ResearchWorkflow
from decisionflow.workflow.mock import MockResearchRoles, MockResearchTools

pytestmark = pytest.mark.integration


async def test_postgres_graph_recovers_with_new_connection_and_compilation(
    database: Database,
) -> None:
    scope = ExecutionScope(project_id=uuid4(), thread_id=uuid4(), run_id=uuid4())

    class CrashTools(MockResearchTools):
        async def collect(self, requests, *, research_round):
            if requests and requests[0].tool == "retrieve_knowledge":
                raise RuntimeError("Synthetic process failure")
            return await super().collect(requests, research_round=research_round)

    async with checkpoint_saver(database.settings) as saver:
        first = ResearchWorkflow(
            scope, "Synthetic question", MockResearchRoles(), CrashTools(), checkpointer=saver
        )
        with pytest.raises(RuntimeError, match="process failure"):
            await first.run()
    roles, tools = MockResearchRoles(), MockResearchTools()
    async with checkpoint_saver(database.settings) as saver:
        restored = ResearchWorkflow(scope, "Synthetic question", roles, tools, checkpointer=saver)
        result = await restored.run(resume=True)
        assert result["status"] == "awaiting_review" and result["role_calls"] == 4
        assert [role for role, _ in roles.calls] == ["analysis", "verification", "synthesis"]
        assert tools.calls == [("retrieve_knowledge",)]
    async with checkpoint_saver(database.settings) as saver:
        again = ResearchWorkflow(
            scope,
            "Synthetic question",
            MockResearchRoles(),
            MockResearchTools(),
            checkpointer=saver,
        )
        assert await again.run(resume=True) == result
