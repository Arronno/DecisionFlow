"""Run the real LangGraph scheduler against deterministic offline roles/tools."""

import asyncio
from uuid import uuid4

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from decisionflow.domain.research import DecisionBrief
from decisionflow.workflow.contracts import ExecutionScope, WorkflowLimits
from decisionflow.workflow.graph import ResearchWorkflow
from decisionflow.workflow.mock import MockResearchRoles, MockResearchTools


def scope() -> ExecutionScope:
    return ExecutionScope(project_id=uuid4(), thread_id=uuid4(), run_id=uuid4())


@pytest.mark.parametrize(
    "scenario,coverage,calls",
    [
        ("complete", "complete", 4),
        ("partial", "partial", 4),
        ("repair", "complete", 6),
        ("contradictory", "insufficient_evidence", 4),
        ("insufficient", "insufficient_evidence", 4),
    ],
)
async def test_scenarios(scenario, coverage, calls) -> None:
    roles, tools = MockResearchRoles(scenario), MockResearchTools(scenario)
    workflow = ResearchWorkflow(
        scope(), "Compare synthetic options", roles, tools, checkpointer=InMemorySaver()
    )
    result = await asyncio.wait_for(workflow.run(), timeout=5)
    assert result["status"] == "awaiting_review", result
    assert result["coverage"] == coverage
    assert result["role_calls"] == calls
    assert result["role_trace"] == [r for r, _ in roles.calls]
    report = DecisionBrief.model_validate(result["report"])
    assert report.usage.physical_attempts == 0
    assert report.decision.kind == (
        "abstain" if coverage == "insufficient_evidence" else "recommend"
    )
    if scenario == "partial":
        assert result["evidence"] and result["research_errors"]
    if scenario == "repair":
        assert result["research_round"] == 1
        assert result["tool_calls"] == 3
    assert (await workflow.run(resume=True)) == result
    with pytest.raises(ValueError, match="already has checkpoints"):
        await workflow.run()


async def test_parallel_branches_wait_for_each_other_before_analysis() -> None:
    external_entered, knowledge_entered = asyncio.Event(), asyncio.Event()

    class Parallel(MockResearchTools):
        async def collect(self, requests, *, research_round):
            if requests[0].tool == "retrieve_knowledge":
                knowledge_entered.set()
                await external_entered.wait()
            else:
                external_entered.set()
                await knowledge_entered.wait()
            return await super().collect(requests, research_round=research_round)

    result = await asyncio.wait_for(
        ResearchWorkflow(
            scope(), "Question", MockResearchRoles(), Parallel(), checkpointer=InMemorySaver()
        ).run(),
        timeout=3,
    )
    assert result["status"] == "awaiting_review"
    assert result["role_trace"] == ["planner", "analysis", "verification", "synthesis"]


@pytest.mark.parametrize(
    "limits,reason",
    [
        (WorkflowLimits(max_role_calls=1), "role_budget_exhausted"),
        (WorkflowLimits(max_tool_calls=0), "tool_budget_exhausted"),
    ],
)
async def test_execution_limits_prevent_expensive_work(limits, reason) -> None:
    roles, tools = MockResearchRoles(), MockResearchTools()
    result = await ResearchWorkflow(
        scope(), "Question", roles, tools, checkpointer=InMemorySaver(), limits=limits
    ).run()
    assert result["status"] == "failed" and result["stop_reason"] == reason
    assert len(roles.calls) == 1
    if reason == "tool_budget_exhausted":
        assert not tools.calls


@pytest.mark.parametrize(
    "limits",
    [
        WorkflowLimits(max_research_rounds=0),
        WorkflowLimits(max_tool_calls=2),
        WorkflowLimits(max_role_calls=4),
    ],
)
async def test_unavailable_repair_budget_produces_abstention(limits) -> None:
    workflow = ResearchWorkflow(
        scope(),
        "Question",
        MockResearchRoles("repair"),
        MockResearchTools("repair"),
        checkpointer=InMemorySaver(),
        limits=limits,
    )
    result = await workflow.run()
    assert result["research_round"] == 0
    assert result["role_calls"] == 4
    assert result["status"] == "awaiting_review"
    assert result["report"]["decision"]["kind"] == "abstain"


async def test_repeated_repair_requests_cannot_loop_past_limit() -> None:
    class AlwaysRepair(MockResearchRoles):
        async def invoke(self, role, context, *, repair=False):
            response = await super().invoke(role, context, repair=repair)
            if role == "verification":
                response["follow_up_requests"] = [
                    {"id": str(uuid4()), "tool": "fetch_url", "url": "https://example.com/fixture"}
                ]
            return response

    result = await ResearchWorkflow(
        scope(),
        "Question",
        AlwaysRepair("insufficient"),
        MockResearchTools("insufficient"),
        checkpointer=InMemorySaver(),
    ).run()
    assert result["research_round"] == 1 and result["role_calls"] == 6
    assert result["report"]["decision"]["kind"] == "abstain"


@pytest.mark.parametrize("persistent", [False, True])
async def test_schema_repair_is_limited_to_one_extra_call(persistent) -> None:
    class Invalid(MockResearchRoles):
        async def invoke(self, role, context, *, repair=False):
            if role == "planner" and (persistent or not repair):
                self.calls.append((role, repair))
                return {"invalid": True}
            return await super().invoke(role, context, repair=repair)

    roles = Invalid()
    result = await ResearchWorkflow(
        scope(), "Question", roles, MockResearchTools(), checkpointer=InMemorySaver()
    ).run()
    assert result["role_calls"] == (2 if persistent else 5)
    assert result["role_trace"][:2] == ["planner", "planner"]
    assert result["status"] == ("failed" if persistent else "awaiting_review")


async def test_role_timeout_and_tool_timeout_are_bounded() -> None:
    class SlowRole(MockResearchRoles):
        async def invoke(self, *args, **kwargs):
            await asyncio.Event().wait()

    limits = WorkflowLimits(node_timeout_seconds=0.02)
    result = await ResearchWorkflow(
        scope(),
        "Question",
        SlowRole(),
        MockResearchTools(),
        checkpointer=InMemorySaver(),
        limits=limits,
    ).run()
    assert result["stop_reason"] == "role_timeout" and result["role_calls"] == 1

    class SlowTools(MockResearchTools):
        async def collect(self, requests, *, research_round):
            if requests[0].tool == "retrieve_knowledge":
                await asyncio.Event().wait()
            return await super().collect(requests, research_round=research_round)

    result = await ResearchWorkflow(
        scope(),
        "Question",
        MockResearchRoles(),
        SlowTools(),
        checkpointer=InMemorySaver(),
        limits=limits,
    ).run()
    assert result["status"] == "awaiting_review" and result["coverage"] == "partial"
    assert result["research_errors"][0]["category"] == "timeout"


async def test_cancellation_flag_stops_before_any_role_call() -> None:
    cancel = asyncio.Event()
    cancel.set()
    roles = MockResearchRoles()
    result = await ResearchWorkflow(
        scope(), "Question", roles, MockResearchTools(), checkpointer=InMemorySaver(), cancel=cancel
    ).run()
    assert result["status"] == "cancelled" and not roles.calls


async def test_deadline_checked_again_after_role_call() -> None:
    from datetime import UTC, datetime, timedelta

    now = datetime.now(UTC)

    class AdvanceClock(MockResearchRoles):
        async def invoke(self, role, context, *, repair=False):
            nonlocal now
            response = await super().invoke(role, context, repair=repair)
            now += timedelta(seconds=10)
            return response

    result = await ResearchWorkflow(
        scope(),
        "Question",
        AdvanceClock(),
        MockResearchTools(),
        checkpointer=InMemorySaver(),
        limits=WorkflowLimits(active_deadline_seconds=1),
        clock=lambda: now,
    ).run()
    assert result["stop_reason"] == "deadline_exhausted" and result["role_calls"] == 1


@pytest.mark.parametrize("change", ["provenance", "verified_claim", "coverage"])
async def test_synthesis_cannot_rewrite_verified_artifacts(change) -> None:
    class Rewriter(MockResearchRoles):
        async def invoke(self, role, context, *, repair=False):
            response = await super().invoke(role, context, repair=repair)
            if role == "synthesis":
                if change == "provenance":
                    response["evidence"][0]["locator"] = "Invented locator"
                elif change == "verified_claim":
                    response["analysis"]["claims"][0]["text"] = "A different claim"
                else:
                    response["coverage"] = "partial"
            return response

    result = await ResearchWorkflow(
        scope(), "Question", Rewriter(), MockResearchTools(), checkpointer=InMemorySaver()
    ).run()
    assert result["status"] == "failed" and result["stop_reason"] == "invalid_report_provenance"


async def test_source_snapshot_must_contain_exact_excerpt() -> None:
    class ChangedSnapshot(MockResearchTools):
        async def snapshots(self, source_ids):
            return {identity: "Changed text" for identity in source_ids}

    result = await ResearchWorkflow(
        scope(), "Question", MockResearchRoles(), ChangedSnapshot(), checkpointer=InMemorySaver()
    ).run()
    assert result["stop_reason"] == "invalid_report_provenance"


async def test_unknown_verification_claim_is_rejected() -> None:
    class WrongAssessment(MockResearchRoles):
        async def invoke(self, role, context, *, repair=False):
            response = await super().invoke(role, context, repair=repair)
            if role == "verification":
                response["assessments"][0]["claim_id"] = str(uuid4())
            return response

    result = await ResearchWorkflow(
        scope(), "Question", WrongAssessment(), MockResearchTools(), checkpointer=InMemorySaver()
    ).run()
    assert result["stop_reason"] == "invalid_verification_reference"


async def test_checkpoint_recovery_preserves_successful_parallel_branch() -> None:
    saver = InMemorySaver()
    execution = scope()

    class Crash(MockResearchTools):
        async def collect(self, requests, *, research_round):
            if requests[0].tool == "retrieve_knowledge":
                raise RuntimeError("Synthetic infrastructure failure")
            return await super().collect(requests, research_round=research_round)

    first_roles, first_tools = MockResearchRoles(), Crash()
    first = ResearchWorkflow(execution, "Question", first_roles, first_tools, checkpointer=saver)
    with pytest.raises(RuntimeError, match="infrastructure"):
        await first.run()
    roles, tools = MockResearchRoles(), MockResearchTools()
    recovered = ResearchWorkflow(execution, "Question", roles, tools, checkpointer=saver)
    result = await recovered.run(resume=True)
    assert result["status"] == "awaiting_review" and result["role_calls"] == 4
    assert [role for role, _ in roles.calls] == ["analysis", "verification", "synthesis"]
    assert tools.calls == [("retrieve_knowledge",)]


async def test_run_checkpoint_keys_isolate_new_runs_on_same_thread() -> None:
    saver = InMemorySaver()
    first = scope()
    second = first.model_copy(update={"run_id": uuid4()})
    for execution in (first, second):
        result = await ResearchWorkflow(
            execution, "Question", MockResearchRoles(), MockResearchTools(), checkpointer=saver
        ).run()
        assert result["role_calls"] == 4 and result["tool_calls"] == 2
    assert first.checkpoint_key != second.checkpoint_key


async def test_checkpoint_rejects_changed_scope_question_or_limits() -> None:
    saver = InMemorySaver()
    execution = scope()
    await ResearchWorkflow(
        execution, "Question", MockResearchRoles(), MockResearchTools(), checkpointer=saver
    ).run()
    changed_question = ResearchWorkflow(
        execution, "Different", MockResearchRoles(), MockResearchTools(), checkpointer=saver
    )
    with pytest.raises(ValueError, match="question"):
        await changed_question.run(resume=True)
    changed_limits = ResearchWorkflow(
        execution,
        "Question",
        MockResearchRoles(),
        MockResearchTools(),
        checkpointer=saver,
        limits=WorkflowLimits(max_role_calls=13),
    )
    with pytest.raises(ValueError, match="limits"):
        await changed_limits.run(resume=True)
    other = ResearchWorkflow(
        scope(), "Question", MockResearchRoles(), MockResearchTools(), checkpointer=saver
    )
    other.config["configurable"]["thread_id"] = execution.checkpoint_key
    with pytest.raises(ValueError, match="scope"):
        await other.run(resume=True)


async def test_missing_checkpoint_cannot_be_resumed() -> None:
    with pytest.raises(ValueError, match="No checkpoint"):
        await ResearchWorkflow(
            scope(),
            "Question",
            MockResearchRoles(),
            MockResearchTools(),
            checkpointer=InMemorySaver(),
        ).run(resume=True)


async def test_snapshot_timeout_is_a_structured_failure() -> None:
    class SlowSnapshot(MockResearchTools):
        async def snapshots(self, source_ids):
            await asyncio.Event().wait()

    result = await ResearchWorkflow(
        scope(),
        "Question",
        MockResearchRoles(),
        SlowSnapshot(),
        checkpointer=InMemorySaver(),
        limits=WorkflowLimits(node_timeout_seconds=0.02),
    ).run()
    assert result["stop_reason"] == "snapshot_timeout"


async def test_task_cancellation_leaves_a_resumable_checkpoint() -> None:
    saver = InMemorySaver()
    execution = scope()
    entered = asyncio.Event()

    class Block(MockResearchRoles):
        async def invoke(self, role, context, *, repair=False):
            if role == "analysis":
                entered.set()
                await asyncio.Event().wait()
            return await super().invoke(role, context, repair=repair)

    first = ResearchWorkflow(
        execution, "Question", Block(), MockResearchTools(), checkpointer=saver
    )
    task = asyncio.create_task(first.run())
    await asyncio.wait_for(entered.wait(), timeout=2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    roles, tools = MockResearchRoles(), MockResearchTools()
    result = await ResearchWorkflow(execution, "Question", roles, tools, checkpointer=saver).run(
        resume=True
    )
    assert result["status"] == "awaiting_review" and tools.calls == []
    assert [role for role, _ in roles.calls] == ["analysis", "verification", "synthesis"]


@pytest.mark.parametrize("invalid", ["question", "checkpoint_size"])
async def test_invalid_report_state_is_repaired_once_then_fails_safely(invalid) -> None:
    class InvalidReport(MockResearchRoles):
        async def invoke(self, role, context, *, repair=False):
            response = await super().invoke(role, context, repair=repair)
            if role == "synthesis":
                if invalid == "question":
                    response["question"] = "Another run's question"
                else:
                    response["proposed_tickets"] = [
                        {
                            "id": str(uuid4()),
                            "title": "Proposal",
                            "body": "x" * 2000,
                            "acceptance_criteria": ["x" * 2000] * 8,
                        }
                        for _ in range(12)
                    ]
            return response

    result = await ResearchWorkflow(
        scope(), "Question", InvalidReport(), MockResearchTools(), checkpointer=InMemorySaver()
    ).run()
    assert result["status"] == "failed" and result["stop_reason"] == "invalid_role_output"
    assert result["role_calls"] == 5
    assert "report" not in result
