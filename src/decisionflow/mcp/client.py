"""Allowlisted MCP client for the installed DecisionFlow stdio entry point."""

import asyncio
import json
import sys
from typing import Any
from uuid import UUID

from anyio import CancelScope, fail_after
from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError as SchemaError
from langchain_core.tools import StructuredTool
from mcp import types
from mcp.client import Client
from mcp.client.stdio import StdioServerParameters
from pydantic import ValidationError

from decisionflow.config import Settings
from decisionflow.domain.research import Contract
from decisionflow.knowledge.retrieval import RetrievalHit
from decisionflow.mcp.contracts import (
    MAX_CALLS,
    TOOLS,
    MCPToolFailure,
    SearchInput,
    SearchResult,
    ToolFailure,
    ToolName,
    bounded_result,
)
from decisionflow.workflow.contracts import ExecutionScope


def server_parameters(
    settings: Settings, scope: ExecutionScope, fingerprint: str
) -> StdioServerParameters:
    config = settings.model_dump(
        mode="json",
        include={
            "database_connect_timeout_seconds",
            "database_statement_timeout_ms",
            "embedding_threads",
            "knowledge_top_k",
            "knowledge_min_score",
            "knowledge_candidate_limit",
            "knowledge_timeout_seconds",
        },
    )
    config.update(
        database_url=settings.database_url.get_secret_value(),
        database_pool_size=1,
        embedding_cache_directory=str(settings.embedding_cache_directory.resolve()),
    )
    return StdioServerParameters(
        command=sys.executable,
        args=["-I", "-m", "decisionflow.mcp.server"],
        env={
            "DECISIONFLOW_MCP_SCOPE": json.dumps(
                {
                    "settings": config,
                    "scope": scope.model_dump(mode="json"),
                    "fingerprint": fingerprint,
                }
            )
        },
    )


def verify_listing(listing: types.ListToolsResult) -> None:
    tools = {tool.name: tool for tool in listing.tools}
    if listing.next_cursor or len(listing.tools) != len(TOOLS) or tools.keys() != TOOLS.keys():
        raise MCPToolFailure("source_unavailable")
    for name, spec in TOOLS.items():
        definition = tools[name]
        if (
            spec.inputs.model_json_schema() != definition.input_schema
            or spec.output.model_json_schema() != definition.output_schema
        ):
            raise MCPToolFailure("source_unavailable")


def decode_result(name: ToolName, result: types.CallToolResult) -> Contract:
    if result.is_error:
        if len(result.content) != 1 or not isinstance(result.content[0], types.TextContent):
            raise MCPToolFailure("source_unavailable")
        try:
            category = ToolFailure.model_validate({"category": result.content[0].text}).category
        except ValidationError:
            raise MCPToolFailure("source_unavailable") from None
        raise MCPToolFailure(category)
    spec = TOOLS[name]
    value = result.structured_content
    try:
        bounded_result(value)
        Draft202012Validator(spec.output.model_json_schema()).validate(value)
        return spec.output.model_validate(value)
    except (SchemaError, ValueError, TypeError, RecursionError):
        raise MCPToolFailure("source_unavailable") from None


def mapped_tool(client: Client, name: ToolName) -> StructuredTool:
    spec = TOOLS[name]

    async def invoke(**kwargs: Any) -> Contract:
        arguments = spec.inputs.model_validate(kwargs).model_dump(mode="json")
        Draft202012Validator(spec.inputs.model_json_schema()).validate(arguments)
        result = await client.session.call_tool(name, arguments)
        return decode_result(name, result)

    return StructuredTool.from_function(
        coroutine=invoke,
        name=name,
        description=spec.description,
        args_schema=spec.inputs,
    )


class ProjectMCP:
    def __init__(self, settings: Settings, scope: ExecutionScope, fingerprint: str) -> None:
        self.parameters = server_parameters(settings, scope, fingerprint)
        self.scope = scope
        self.timeout = min(settings.knowledge_timeout_seconds + 3, 60)
        self.lock = asyncio.Lock()
        self.calls = 0

    async def call(self, name: ToolName, arguments: dict[str, Any]) -> Contract:
        if name not in TOOLS:
            raise MCPToolFailure("invalid_tool")
        spec = TOOLS[name]
        try:
            Draft202012Validator(spec.inputs.model_json_schema()).validate(arguments)
            request = spec.inputs.model_validate(arguments)
        except (ValidationError, SchemaError):
            raise MCPToolFailure("invalid_tool") from None
        if request.project_id != self.scope.project_id:
            raise MCPToolFailure("policy_denied")
        cancel = CancelScope()

        async def exchange() -> Contract:
            try:
                with cancel, fail_after(self.timeout):
                    async with self.lock:
                        if self.calls >= MAX_CALLS:
                            raise MCPToolFailure("policy_denied")
                        self.calls += 1
                        async with Client(
                            self.parameters, mode="legacy", cache=None, input_required_max_rounds=0
                        ) as client:
                            try:
                                verify_listing(await client.list_tools())
                                result = await mapped_tool(client, name).ainvoke(
                                    request.model_dump(mode="json")
                                )
                            except MCPToolFailure as exc:
                                failure = exc
                            else:
                                return spec.output.model_validate(result)
                        raise failure
            except TimeoutError:
                raise MCPToolFailure("timeout") from None
            except MCPToolFailure:
                raise
            except Exception:
                raise MCPToolFailure("source_unavailable") from None
            raise asyncio.CancelledError

        # The task owns both the AnyIO cancel scope and the subprocess context.
        # Shield it from caller cancellation so the SDK can finish reaping the child.
        task = asyncio.create_task(exchange())
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            cancel.cancel()
            await asyncio.shield(asyncio.gather(task, return_exceptions=True))
            raise

    async def search(
        self,
        project_id: UUID,
        query: str,
        *,
        top_k: int,
    ) -> list[RetrievalHit]:
        request = SearchInput(project_id=project_id, query=query, top_k=top_k)
        result = await self.call("search_knowledge_base", request.model_dump(mode="json"))
        hits = SearchResult.model_validate(result).hits
        if len(hits) > top_k:
            raise MCPToolFailure("source_unavailable")
        return list(hits)
