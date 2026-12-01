"""Project/run-scoped MCP tools with approval-gated local writes over stdio."""

import asyncio
import json
import os
from typing import Any

from mcp import types
from mcp.server import Server
from mcp.server.context import ServerRequestContext
from mcp.server.stdio import stdio_server
from pydantic import TypeAdapter, ValidationError
from sqlalchemy import and_, select

from decisionflow.config import Settings
from decisionflow.domain.research import Contract
from decisionflow.knowledge.documents import load_snapshot
from decisionflow.knowledge.errors import DocumentError
from decisionflow.knowledge.extraction_contracts import Segment
from decisionflow.knowledge.retrieval import RetrievalService
from decisionflow.mcp.contracts import (
    MAX_CALLS,
    TOOLS,
    ApprovedDecision,
    DecisionsInput,
    DecisionsResult,
    DocumentInput,
    DocumentResult,
    MCPToolFailure,
    ScopedInput,
    SearchInput,
    SearchResult,
    TicketInput,
    bounded_result,
)
from decisionflow.persistence.database import Database
from decisionflow.persistence.models import ReportReview, ReportRevision, Run
from decisionflow.services import tickets
from decisionflow.services.runs import RunConflict, ScopedNotFound
from decisionflow.workflow.contracts import ExecutionScope

SEGMENTS = TypeAdapter(list[Segment])


class ProjectTools:
    def __init__(
        self, database: Database, scope: ExecutionScope, retrieval: RetrievalService
    ) -> None:
        self.database, self.scope, self.retrieval = database, scope, retrieval

    async def invoke(self, request: ScopedInput) -> Contract:
        if request.project_id != self.scope.project_id:
            raise MCPToolFailure("policy_denied")
        async with self.database.sessions() as session:
            run = await session.scalar(
                select(Run.id).where(
                    Run.id == self.scope.run_id,
                    Run.project_id == self.scope.project_id,
                    Run.thread_id == self.scope.thread_id,
                    Run.effective_config["workflow"].astext == "research",
                )
            )
        if run is None:
            raise MCPToolFailure("policy_denied")
        if isinstance(request, TicketInput):
            if request.run_id != self.scope.run_id:
                raise MCPToolFailure("policy_denied")
            return await tickets.create(self.database, request)
        if isinstance(request, SearchInput):
            hits = await self.retrieval.search(
                self.scope.project_id,
                request.query,
                document_ids=request.document_ids,
                top_k=request.top_k,
            )
            return SearchResult(hits=tuple(hits))
        if isinstance(request, DocumentInput):
            return await self.document(request)
        if isinstance(request, DecisionsInput):
            return await self.decisions(request)
        raise MCPToolFailure("invalid_tool")

    async def document(self, request: DocumentInput) -> DocumentResult:
        async with self.database.sessions() as session:
            document, snapshot = await load_snapshot(
                session, self.scope.project_id, request.document_id
            )
        segment = next(
            (
                segment
                for segment in SEGMENTS.validate_python(snapshot.segments)
                if (request.page is None or segment.page == request.page)
                and (request.section is None or segment.heading == request.section)
            ),
            None,
        )
        if segment is None:
            raise MCPToolFailure("source_unavailable")
        end = min(segment.end, segment.start + 4000)
        return DocumentResult(
            document_id=document.id,
            snapshot_id=snapshot.id,
            filename=document.filename,
            version=document.version,
            excerpt=snapshot.text[segment.start : end],
            start=segment.start,
            end=end,
            page=segment.page,
            heading=segment.heading,
            truncated=end < segment.end,
        )

    async def decisions(self, request: DecisionsInput) -> DecisionsResult:
        async with self.database.sessions() as session:
            rows = (
                await session.execute(
                    select(
                        ReportReview.run_id,
                        ReportReview.revision,
                        ReportReview.id,
                        ReportReview.created_at,
                        ReportRevision.report["decision"],
                    )
                    .join(
                        ReportRevision,
                        and_(
                            ReportRevision.run_id == ReportReview.run_id,
                            ReportRevision.project_id == ReportReview.project_id,
                            ReportRevision.revision == ReportReview.revision,
                        ),
                    )
                    .join(
                        Run,
                        and_(
                            Run.id == ReportReview.run_id, Run.project_id == ReportReview.project_id
                        ),
                    )
                    .where(
                        ReportReview.project_id == self.scope.project_id,
                        ReportReview.decision == "approve",
                        Run.status == "approved",
                    )
                    .order_by(ReportReview.created_at.desc(), ReportReview.id.desc())
                    .offset(request.offset)
                    .limit(request.limit)
                )
            ).all()
        return DecisionsResult(
            decisions=tuple(
                ApprovedDecision.model_validate(
                    {
                        "run_id": run_id,
                        "revision": revision,
                        "review_id": review_id,
                        "reviewed_at": reviewed_at,
                        "decision": decision,
                    }
                )
                for run_id, revision, review_id, reviewed_at, decision in rows
            )
        )


def build_server(tools: ProjectTools, timeout: float) -> Server[Any]:
    definitions = {
        name: types.Tool(
            name=name,
            description=spec.description,
            input_schema=spec.inputs.model_json_schema(),
            output_schema=spec.output.model_json_schema(),
            annotations=types.ToolAnnotations(read_only_hint=name != "create_draft_ticket"),
        )
        for name, spec in TOOLS.items()
    }
    lock = asyncio.Lock()
    calls = 0

    async def list_tools(
        _: ServerRequestContext[Any],
        params: types.PaginatedRequestParams | None,
    ) -> types.ListToolsResult:
        return types.ListToolsResult(
            tools=list(definitions.values()) if not (params and params.cursor) else []
        )

    async def call_tool(
        _: ServerRequestContext[Any],
        params: types.CallToolRequestParams,
    ) -> types.CallToolResult:
        nonlocal calls
        try:
            spec = TOOLS.get(params.name)
            if spec is None:
                raise MCPToolFailure("invalid_tool")
            try:
                request = spec.inputs.model_validate(params.arguments or {})
            except ValidationError:
                raise MCPToolFailure("invalid_tool") from None
            async with asyncio.timeout(timeout), lock:
                if calls >= MAX_CALLS:
                    raise MCPToolFailure("policy_denied")
                calls += 1
                data = (await tools.invoke(request)).model_dump(mode="json")
                bounded_result(data)
            return types.CallToolResult(content=[], structured_content=data)
        except (ScopedNotFound, PermissionError):
            failure = MCPToolFailure("policy_denied")
        except RunConflict:
            failure = MCPToolFailure("invalid_tool")
        except DocumentError as exc:
            failure = MCPToolFailure(
                "timeout"
                if exc.category == "knowledge_timeout"
                else "invalid_tool"
                if exc.status == 422
                else "source_unavailable"
            )
        except TimeoutError:
            failure = MCPToolFailure("timeout")
        except MCPToolFailure as exc:
            failure = exc
        except Exception:
            failure = MCPToolFailure("source_unavailable")
        return types.CallToolResult(
            content=[types.TextContent(type="text", text=failure.category)],
            is_error=True,
        )

    return Server(
        "decisionflow",
        on_list_tools=list_tools,
        on_call_tool=call_tool,
        get_tool_input_schema=lambda name: (
            definition.input_schema if (definition := definitions.get(name)) else None
        ),
    )


async def main() -> None:
    try:
        payload = json.loads(os.environ["DECISIONFLOW_MCP_SCOPE"])
        settings = Settings(_env_file=None, **payload["settings"])
        scope = ExecutionScope.model_validate(payload["scope"])
        fingerprint = payload["fingerprint"]
    except (KeyError, TypeError, ValueError):
        raise SystemExit("Invalid DecisionFlow MCP launch configuration") from None
    database = Database(settings)
    try:
        retrieval = RetrievalService(database, fingerprint=fingerprint)
        server = build_server(
            ProjectTools(database, scope, retrieval), settings.knowledge_timeout_seconds
        )
        async with stdio_server() as (read, write):
            await server.run(read, write, server.create_initialization_options())
    finally:
        await database.close()


if __name__ == "__main__":
    asyncio.run(main())
