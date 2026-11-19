"""Bounded LangChain tool calling, schemas and call/result linkage."""

import pytest
from langchain_core.messages import AIMessage

from decisionflow.research.dispatch import dispatch_tool_calls, research_tool_schemas
from decisionflow.workflow.contracts import EvidenceBatch


class Tools:
    def __init__(self):
        self.calls = []

    async def collect(self, requests, *, research_round):
        self.calls.append((requests, research_round))
        return EvidenceBatch()


def call(name="fetch_url", args=None, id="call-1"):
    return {
        "name": name,
        "args": {"url": "https://example.org/"} if args is None else args,
        "id": id,
        "type": "tool_call",
    }


async def test_linked_tool_responses_and_operator_owned_schemas():
    tools = Tools()
    result = await dispatch_tool_calls(
        AIMessage(content="", tool_calls=[call()]), tools, research_round=0, remaining_calls=1
    )
    assert len(result) == 1 and result[0].tool_call_id == "call-1"
    assert "untrusted_research_data" in result[0].content
    assert len(tools.calls) == 1
    schemas = research_tool_schemas()
    assert [schema["function"]["name"] for schema in schemas] == ["fetch_url", "search_wikipedia"]
    assert schemas[0]["function"]["parameters"]["additionalProperties"] is False


@pytest.mark.parametrize(
    "calls,budget",
    [
        ([call()], 0),
        ([call(), call(id="call-2", name="execute_shell")], 2),
        (
            [call(), call(id="call-2", args={"url": "https://example.org", "project_id": "other"})],
            2,
        ),
        ([call(), call()], 2),
        ([call(args={"url": "http://example.org"})], 1),
    ],
)
async def test_whole_batch_validation_before_any_effects(calls, budget):
    tools = Tools()
    with pytest.raises(ValueError):
        await dispatch_tool_calls(
            AIMessage(content="", tool_calls=calls), tools, research_round=0, remaining_calls=budget
        )
    assert tools.calls == []
