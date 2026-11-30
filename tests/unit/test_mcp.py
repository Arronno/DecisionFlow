"""MCP schema validation and subprocess lifecycle without network access."""

import asyncio
import os
import sys
from uuid import uuid4

import pytest
from mcp import types
from mcp.client.stdio import StdioServerParameters

from decisionflow.config import Settings
from decisionflow.mcp.client import ProjectMCP, decode_result, verify_listing
from decisionflow.mcp.contracts import TOOLS, MCPToolFailure
from decisionflow.workflow.contracts import ExecutionScope


def client():
    scope = ExecutionScope(project_id=uuid4(), thread_id=uuid4(), run_id=uuid4())
    return ProjectMCP(Settings(_env_file=None), scope, "test-fingerprint")


def test_discovery_rejects_extra_drifted_or_duplicate_tools():
    listed = [
        types.Tool(
            name=name,
            input_schema=spec.inputs.model_json_schema(),
            output_schema=spec.output.model_json_schema(),
        )
        for name, spec in TOOLS.items()
    ]
    verify_listing(types.ListToolsResult(tools=listed))
    changed = listed[0].model_copy(update={"input_schema": {"type": "object"}})
    for tools in ([changed, *listed[1:]], [listed[0], *listed], [listed[0], *listed[:-1]]):
        with pytest.raises(MCPToolFailure, match="source_unavailable"):
            verify_listing(types.ListToolsResult(tools=tools))


@pytest.mark.parametrize("value", [None, [], {"hits": [{}]}, {"hits": ["z" * 225_000]}])
def test_structured_result_rejects_malformed_or_oversize_payload(value):
    with pytest.raises(MCPToolFailure, match="source_unavailable"):
        decode_result(
            "search_knowledge_base", types.CallToolResult(content=[], structured_content=value)
        )


async def test_client_rejects_invalid_and_out_of_scope_requests_before_spawn():
    mcp = client()
    with pytest.raises(MCPToolFailure, match="policy_denied"):
        await mcp.call("search_knowledge_base", {"project_id": str(uuid4()), "query": "hello"})
    with pytest.raises(MCPToolFailure, match="invalid_tool"):
        await mcp.call(
            "search_knowledge_base",
            {"project_id": str(mcp.scope.project_id), "query": "hello", "top_k": 100},
        )
    assert mcp.calls == 0


@pytest.mark.parametrize("cancelled", [False, True])
async def test_timeout_and_cancellation_reap_stalled_stdio_child(tmp_path, cancelled, monkeypatch):
    marker = tmp_path / "pid"
    # Exercise the SDK startup boundary with a child that never sends a handshake
    # and exits cleanly once its stdin closes.
    monkeypatch.setenv("GEMINI_API_KEY", "ambient-synthetic-secret")
    mcp = client()
    assert set(mcp.parameters.env or {}) == {"DECISIONFLOW_MCP_SCOPE"}
    mcp.parameters = StdioServerParameters(
        command=sys.executable,
        args=[
            "-I",
            "-c",
            "import os,sys,pathlib; "
            "assert 'GEMINI_API_KEY' not in os.environ; "
            "pathlib.Path(sys.argv[1]).write_text(str(os.getpid())); sys.stdin.read()",
            str(marker),
        ],
    )
    mcp.timeout = 5 if cancelled else 0.5
    task = asyncio.create_task(
        mcp.call("list_project_decisions", {"project_id": str(mcp.scope.project_id)})
    )
    async with asyncio.timeout(3):
        while not marker.exists():
            await asyncio.sleep(0.01)
    if cancelled:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    else:
        with pytest.raises(MCPToolFailure, match="timeout"):
            await task
    with pytest.raises(ProcessLookupError):
        os.kill(int(marker.read_text()), 0)


@pytest.mark.parametrize("invalid_frame", [False, True])
async def test_stdio_exit_or_invalid_frame_returns_controlled_failure(invalid_frame):
    mcp = client()
    mcp.parameters = StdioServerParameters(
        command=sys.executable,
        args=[
            "-I",
            "-c",
            f"import sys; sys.stdin.readline(); "
            f"print('not a protocol message', flush=True) if {invalid_frame!r} else None; "
            "sys.exit(2)",
        ],
    )
    with pytest.raises(MCPToolFailure, match="source_unavailable"):
        await mcp.call("list_project_decisions", {"project_id": str(mcp.scope.project_id)})
