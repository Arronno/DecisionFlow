"""Real PostgreSQL sources, scoped evidence, cache and replay tests; fake HTTP."""

from uuid import uuid4

import httpx
import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError, IntegrityError

from decisionflow.domain.research import DiscoveryRequest, FetchRequest
from decisionflow.persistence.database import Database
from decisionflow.persistence.models import Evidence, Source
from decisionflow.research.fetch import FetchPolicy, SafeFetcher
from decisionflow.research.tools import PersistedResearchTools
from decisionflow.services.projects import create_project
from decisionflow.services.runs import submit
from decisionflow.workflow.contracts import ExecutionScope

pytestmark = pytest.mark.integration


async def setup_tools(database, *, project=None, key="run", handler=None, cache=3600):
    project = project or await create_project(database, "Research project", "")
    run = await submit(database, project.id, "Research question", key)
    scope = ExecutionScope(project_id=project.id, thread_id=run.thread_id, run_id=run.id)

    async def resolve(host):
        return ("93.184.216.34",)

    fetcher = SafeFetcher(
        FetchPolicy(hosts=("example.org", "en.wikipedia.org")),
        resolver=resolve,
        transport=httpx.MockTransport(
            handler or (lambda request: response(b"Synthetic source facts."))
        ),
    )
    return project, PersistedResearchTools(database, scope, fetcher, cache_seconds=cache)


def response(body, content_type="text/plain"):
    return httpx.Response(
        200, headers={"content-type": content_type}, stream=httpx.ByteStream(body)
    )


def request(url="https://example.org/docs"):
    return FetchRequest(id=uuid4(), tool="fetch_url", url=url)


async def test_cache_replay_project_scope_and_immutable_snapshots(database: Database):
    hits = []

    def handler(req):
        hits.append(req)
        return response(b"Version one" if len(hits) == 1 else b"Version two")

    project, tools = await setup_tools(database, handler=handler)
    batch = await tools.collect((request(),), research_round=0)
    replay = await tools.collect((request(),), research_round=1)
    assert batch == replay and len(hits) == 1
    _, sibling = await setup_tools(database, project=project, key="sibling", handler=handler)
    cached = await sibling.collect((request(),), research_round=0)
    assert cached.references == batch.references and len(hits) == 1
    assert cached.evidence[0].id != batch.evidence[0].id
    _, fresh = await setup_tools(database, project=project, key="fresh", handler=handler, cache=0)
    updated = await fresh.collect((request(),), research_round=0)
    assert updated.references[0].id != batch.references[0].id and len(hits) == 2
    old_id = batch.references[0].id
    assert (await tools.snapshots((old_id,)))[old_id] == "Version one"
    assert updated.evidence[0].excerpt == "Version two"
    _, other = await setup_tools(database)
    with pytest.raises(PermissionError):
        await other.snapshots((old_id,))
    with pytest.raises(PermissionError):
        await fresh.snapshots((old_id,))
    for table in ("sources", "evidence"):
        async with database.sessions.begin() as session:
            with pytest.raises(DBAPIError, match="append-only"):
                await session.execute(text(f"UPDATE {table} SET created_at=now()"))
    async with database.sessions() as session:
        assert await session.scalar(select(func.count()).select_from(Source)) == 2
        assert await session.scalar(select(func.count()).select_from(Evidence)) == 3


async def test_cross_project_fk_and_scope_authorization(database: Database):
    _, tools = await setup_tools(database)
    batch = await tools.collect((request(),), research_round=0)
    _, other = await setup_tools(database)
    async with database.sessions.begin() as session:
        session.add(
            Evidence(
                project_id=other.scope.project_id,
                run_id=other.scope.run_id,
                source_id=batch.references[0].id,
                excerpt="fact",
                locator="test",
                relevance=0,
                retrieved_at=batch.evidence[0].retrieved_at,
            )
        )
        with pytest.raises(IntegrityError):
            await session.flush()
    invalid = PersistedResearchTools(
        database, tools.scope.model_copy(update={"thread_id": uuid4()}), tools.fetcher
    )
    with pytest.raises(PermissionError):
        await invalid.collect((request(),), research_round=0)


async def test_discovery_fetches_article_snapshots_with_partial_results(database: Database):
    hits = []

    def handler(req):
        hits.append(req)
        if req.url.path == "/w/api.php":
            return response(
                b'{"query":{"search":[{"title":"Reliable source"}]}}', "application/json"
            )
        return response(b"Article snapshot, not an API search snippet.")

    _, tools = await setup_tools(database, handler=handler)
    discovery = DiscoveryRequest(id=uuid4(), tool="search_wikipedia", query="Reliable")
    blocked = request("https://unlisted.invalid/")
    batch = await tools.collect((discovery, blocked), research_round=0)
    assert len(batch.evidence) == 1 and len(batch.errors) == 1
    assert batch.errors[0].request_id == blocked.id
    assert str(batch.references[0].url) == "https://en.wikipedia.org/wiki/Reliable_source"
    assert "Article snapshot" in batch.evidence[0].excerpt
    assert hits[0].url.params["srlimit"] == "2"


async def test_concurrent_fetches_share_evidence(database: Database):
    import asyncio

    hits = []

    def handler(req):
        hits.append(req)
        return response(b"Concurrent facts")

    _, tools = await setup_tools(database, handler=handler)
    first, second = await asyncio.gather(
        tools.collect((request(),), research_round=0), tools.collect((request(),), research_round=0)
    )
    assert first == second and len(hits) == 1


async def test_graph_uses_persisted_sources_and_exact_snapshot_validation(database: Database):
    from langgraph.checkpoint.memory import InMemorySaver

    from decisionflow.workflow.graph import ResearchWorkflow
    from decisionflow.workflow.mock import MockResearchRoles

    _, tools = await setup_tools(database)
    tools.fetcher.policy = FetchPolicy(hosts=("example.com",))
    graph = ResearchWorkflow(
        tools.scope, "Synthetic question", MockResearchRoles(), tools, checkpointer=InMemorySaver()
    )
    result = await graph.run()
    assert result["status"] == "awaiting_review"
    report = result["report"]
    assert report["evidence"][0]["excerpt"] == "Synthetic source facts."
    assert report["references"][0]["url"] == "https://example.com/fixture"


async def test_curated_success_survives_invalid_discovery_response(database: Database):
    def handler(req):
        if req.url.path == "/w/api.php":
            return response(b'{"unexpected":true}', "application/json")
        return response(b"Official documentation snapshot")

    _, tools = await setup_tools(database, handler=handler)
    tools.curated_urls = ("https://example.org/asyncio",)
    batch = await tools.collect(
        (DiscoveryRequest(id=uuid4(), tool="search_wikipedia", query="asyncio"),), research_round=0
    )
    assert batch.evidence[0].excerpt == "Official documentation snapshot"
    assert batch.errors[0].category == "source_unavailable"
