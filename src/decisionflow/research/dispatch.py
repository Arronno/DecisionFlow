"""LangChain tool schemas and bounded dispatch with linked ToolMessage responses."""

import json
from uuid import uuid4

from langchain_core.messages import AIMessage, ToolMessage
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from decisionflow.domain.research import DiscoveryRequest, FetchRequest, ToolRequest
from decisionflow.workflow.contracts import ResearchTools


class FetchArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: str = Field(min_length=1, max_length=2048)


class DiscoveryArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str = Field(min_length=1, max_length=200)


def research_tool_schemas() -> list[dict[str, object]]:
    """Pass these explicit schemas to a chat model's bind_tools method."""
    return [
        {
            "type": "function",
            "function": {
                "name": name,
                "description": description,
                "parameters": arguments.model_json_schema(),
            },
        }
        for name, description, arguments in (
            (
                "fetch_url",
                "Fetch an operator-allowlisted HTTPS source as untrusted evidence.",
                FetchArguments,
            ),
            (
                "search_wikipedia",
                "Discover bounded Wikipedia and curated source candidates.",
                DiscoveryArguments,
            ),
        )
    ]


async def dispatch_tool_calls(
    message: AIMessage,
    tools: ResearchTools,
    *,
    research_round: int,
    remaining_calls: int,
) -> tuple[ToolMessage, ...]:
    if not 0 <= research_round <= 3:
        raise ValueError("Research round exceeds limits")
    calls = message.tool_calls
    if message.invalid_tool_calls or not calls or len(calls) > min(8, remaining_calls):
        raise ValueError("Invalid tool call batch or tool budget exceeded")
    ids = [call.get("id") for call in calls]
    if any(not item or len(item) > 200 for item in ids) or len(set(ids)) != len(ids):
        raise ValueError("Tool call IDs must be unique and nonempty")
    # Validate the entire batch before causing network or persistence effects.
    requests: list[ToolRequest] = []
    for call in calls:
        try:
            if call["name"] == "fetch_url":
                args = FetchArguments.model_validate(call["args"])
                requests.append(FetchRequest(id=uuid4(), tool="fetch_url", url=args.url))
            elif call["name"] == "search_wikipedia":
                query = DiscoveryArguments.model_validate(call["args"])
                requests.append(
                    DiscoveryRequest(id=uuid4(), tool="search_wikipedia", query=query.query)
                )
            else:
                raise ValueError("Tool name is not allowlisted")
        except ValidationError:
            raise ValueError("Tool arguments failed validation") from None
    result: list[ToolMessage] = []
    for call, request in zip(calls, requests, strict=True):
        batch = await tools.collect((request,), research_round=research_round)
        result.append(
            ToolMessage(
                content=json.dumps({"untrusted_research_data": batch.model_dump(mode="json")}),
                tool_call_id=call["id"],
                name=call["name"],
            )
        )
    return tuple(result)
