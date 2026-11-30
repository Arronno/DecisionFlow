"""Scoped SQL retrieval, replay-stable document citations and graph integration."""

import asyncio
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import func, select
from tokenizers import Tokenizer, models, pre_tokenizers

from decisionflow.api.app import create_app
from decisionflow.domain.research import DecisionBrief, KnowledgeRequest
from decisionflow.knowledge.indexing import execute as index_document
from decisionflow.knowledge.indexing import request_index
from decisionflow.knowledge.retrieval import RetrievalService
from decisionflow.knowledge.staging import submit as upload
from decisionflow.knowledge.worker import execute as extract_document
from decisionflow.persistence.models import (
    DocumentIndex,
    Evidence,
    Job,
    KnowledgeCollection,
    Source,
)
from decisionflow.persistence.queue import Queue
from decisionflow.research.tools import PersistedResearchTools
from decisionflow.services.projects import create_project
from decisionflow.services.runs import read, submit
from decisionflow.worker import process_claim
from decisionflow.workflow.contracts import ExecutionScope
from decisionflow.workflow.execution import FixtureFetcher, execute

pytestmark = pytest.mark.integration


class FakeEmbedder:
    def __init__(self, axis=0):
        self.axis, self.calls = axis, 0

    def prepare(self):
        value = Tokenizer(models.WordPiece({"[UNK]": 0}, unk_token="[UNK]"))
        value.pre_tokenizer = pre_tokenizers.Whitespace()
        return value

    def embed(self, texts):
        self.calls += 1
        vector = [0.0] * 384
        vector[self.axis] = 1.0
        return [vector[:] for _ in texts]


async def body(value):
    yield value.encode()


async def indexed(
    database,
    *,
    project=None,
    key="doc",
    text="Queue workers renew expiring leases.",
    axis=0,
    previous=None,
    embedder=None,
):
    project = project or (await create_project(database, "Knowledge", "")).id
    document = await upload(
        database, project, "notes.md", "text/markdown", key, body(text), previous
    )
    queue = Queue(database)
    async with database.sessions() as session:
        job_id = await session.scalar(select(Job.id).where(Job.document_id == document.id))
    claim = await queue.claim("extract-worker", job_id)
    assert await process_claim(queue, claim, lambda c: extract_document(database, c))
    index = await request_index(database, project, document.id)
    queue = Queue(database)
    async with database.sessions() as session:
        job_id = await session.scalar(select(Job.id).where(Job.index_id == index.id))
    claim = await queue.claim("index-worker", job_id)
    assert await process_claim(
        queue, claim, lambda c: index_document(database, c, embedder or FakeEmbedder(axis))
    )
    return document, index


async def research_tools(database, project, backend=None):
    run = await submit(
        database, project, "Synthetic knowledge question", "research", workflow="research"
    )
    scope = ExecutionScope(project_id=project, thread_id=run.thread_id, run_id=run.id)
    return run, PersistedResearchTools(
        database,
        scope,
        FixtureFetcher(),
        retrieval=RetrievalService(database, embedder=backend or FakeEmbedder()),
    )


async def test_exact_scoped_search_threshold_and_current_revisions(database):
    first, _ = await indexed(database)
    unrelated, _ = await indexed(
        database, project=first.project_id, key="other", text="Unrelated embedding notes.", axis=1
    )
    foreign, _ = await indexed(database)
    backend = FakeEmbedder()
    service = RetrievalService(database, embedder=backend)
    result = await service.search(first.project_id, "worker leases")
    assert [h.document_id for h in result] == [first.id]
    assert result[0].score == pytest.approx(1)
    assert result[0].text == "Queue workers renew expiring leases."
    assert (await service.search(first.project_id, "leases", document_ids=(unrelated.id,))) == []
    from decisionflow.services.runs import ScopedNotFound

    with pytest.raises(ScopedNotFound):
        await service.search(first.project_id, "leases", document_ids=(foreign.id,))
    # An unindexed new revision prevents silently falling back to old facts.
    newer = await upload(
        database,
        first.project_id,
        "notes.md",
        "text/markdown",
        "new",
        body("Revised facts"),
        first.id,
    )
    assert (await service.search(first.project_id, "leases")) == []
    historical = await service.search(first.project_id, "leases", document_ids=(first.id,))
    assert historical[0].version == 1 and historical[0].document_id != newer.id


async def test_empty_project_needs_no_model_and_query_policy_is_bounded(database):
    project = await create_project(database, "Empty", "")

    class Never(FakeEmbedder):
        def embed(self, texts):
            raise AssertionError("No eligible index must not load/embed")

    service = RetrievalService(database, embedder=Never())
    assert await service.search(project.id, "query") == []
    from decisionflow.knowledge.errors import DocumentError

    for query in (" ", "\x00", "x" * 1001):
        with pytest.raises(DocumentError):
            await service.search(project.id, query)


async def test_knowledge_evidence_replays_across_revision_changes(database):
    first, _ = await indexed(database, text="# Heading\nQueue workers renew leases.")
    run, tools = await research_tools(database, first.project_id)
    request = KnowledgeRequest(id=uuid4(), tool="retrieve_knowledge", query="Queue leases")
    batch = await tools.collect((request,), research_round=0)
    assert len(batch.evidence) == len(batch.references) == 1
    reference, evidence = batch.references[0], batch.evidence[0]
    assert reference.document_id == first.id and reference.url is None
    assert "Heading; characters" in evidence.locator
    snapshots = await tools.snapshots((reference.id,))
    assert evidence.excerpt in snapshots[reference.id]
    await indexed(
        database,
        project=first.project_id,
        key="v2",
        text="# Heading\nNew worker policy.",
        previous=first.id,
    )
    assert await tools.collect((request,), research_round=1) == batch
    other_run = await submit(
        database, first.project_id, "Other question", "other-run", workflow="research"
    )
    other_scope = ExecutionScope(
        project_id=first.project_id, thread_id=other_run.thread_id, run_id=other_run.id
    )
    other_tools = PersistedResearchTools(database, other_scope, FixtureFetcher())
    with pytest.raises(PermissionError):
        await other_tools.snapshots((reference.id,))
    changed = request.model_copy(update={"query": "different"})
    error = await tools.collect((changed,), research_round=1)
    assert error.errors[0].category == "invalid_tool"
    async with database.sessions() as session:
        assert await session.scalar(select(func.count()).select_from(KnowledgeCollection)) == 1
        stored = await session.scalar(select(Evidence).where(Evidence.run_id == run.id))
        assert stored.chunk_id is not None
        source = await session.get(Source, reference.id)
        assert source.snapshot is None and source.document_snapshot_id is not None


async def test_empty_result_is_pinned_even_after_new_index_appears(database):
    project = await create_project(database, "No sources yet", "")
    _, tools = await research_tools(database, project.id)
    request = KnowledgeRequest(id=uuid4(), tool="retrieve_knowledge", query="leases")
    empty = await tools.collect((request,), research_round=0)
    assert empty.evidence == ()
    await indexed(database, project=project.id)
    assert await tools.collect((request,), research_round=1) == empty
    fresh = request.model_copy(update={"id": uuid4()})
    assert len((await tools.collect((fresh,), research_round=1)).evidence) == 1


async def test_parallel_knowledge_requests_keep_stable_source_and_evidence_ids(database):
    document, _ = await indexed(database)
    _, tools = await research_tools(database, document.project_id)
    requests = [
        KnowledgeRequest(id=uuid4(), tool="retrieve_knowledge", query="leases") for _ in range(2)
    ]
    first, second = await asyncio.gather(*(tools.collect((r,), research_round=0) for r in requests))
    assert first.evidence == second.evidence and first.references == second.references
    async with database.sessions() as session:
        assert await session.scalar(select(func.count()).select_from(Source)) == 1
        assert await session.scalar(select(func.count()).select_from(Evidence)) == 1
        assert await session.scalar(select(func.count()).select_from(KnowledgeCollection)) == 2


async def test_search_api_scope_and_document_citation_report(database):
    document, _ = await indexed(database)
    settings = database.settings.model_copy(
        update={
            "operator_api_token": SecretStr("knowledge"),
            "llm_max_input_tokens_per_run": 100000,
        }
    )
    database.settings = settings
    app = create_app(settings)
    headers = {"Authorization": "Bearer knowledge"}
    path = f"/api/v1/projects/{document.project_id}/knowledge/search"
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client,
    ):
        app.state.knowledge = RetrievalService(database, embedder=FakeEmbedder())
        assert (await client.post(path, json={"query": "leases"})).status_code == 401
        response = await client.post(path, json={"query": "leases"}, headers=headers)
        assert response.status_code == 200, response.text
        assert response.json()["hits"][0]["document_id"] == str(document.id)
        assert response.json()["score_kind"] == "cosine_similarity"
        assert response.json()["semantic_support_verified"] is False
        assert (
            await client.post(
                path, json={"query": "leases", "document_ids": [str(uuid4())]}, headers=headers
            )
        ).status_code == 404
        run = await submit(
            database,
            document.project_id,
            "Synthetic research with project knowledge",
            "report",
            workflow="research",
        )
        queue = Queue(database)
        claim = await queue.claim("research-worker")
        assert await process_claim(
            queue, claim, lambda c: execute(database, c, embedder=FakeEmbedder())
        )
        result = await read(database, document.project_id, run.id)
        assert result["status"] == "awaiting_review", result["stop_reason"]
        report = await client.get(
            f"/api/v1/research/runs/{run.id}/report",
            params={"project_id": str(document.project_id)},
            headers=headers,
        )
        assert report.status_code == 200
        brief = DecisionBrief.model_validate(report.json())
        assert any(ref.document_id == document.id for ref in brief.references)
        assert "project evidence" in brief.scope
        assert brief.usage.physical_attempts == 4


async def test_missing_model_maps_to_api_unavailable_and_tool_error(database):
    document, _ = await indexed(database)
    settings = database.settings.model_copy(update={"operator_api_token": SecretStr("missing")})
    app = create_app(settings)
    headers = {"Authorization": "Bearer missing"}
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client,
    ):
        response = await client.post(
            f"/api/v1/projects/{document.project_id}/knowledge/search",
            json={"query": "leases"},
            headers=headers,
        )
        assert response.status_code == 503
        assert response.json()["detail"] == "embedding_cache_missing"
    run = await submit(database, document.project_id, "Synthetic", "missing", workflow="research")
    scope = ExecutionScope(project_id=document.project_id, thread_id=run.thread_id, run_id=run.id)
    tools = PersistedResearchTools(database, scope, FixtureFetcher())
    batch = await tools.collect(
        (KnowledgeRequest(id=uuid4(), tool="retrieve_knowledge", query="leases"),), research_round=0
    )
    assert batch.errors[0].category == "source_unavailable" and not batch.evidence


async def test_multiple_chunk_citations_and_long_document_snapshot(database):
    document, _ = await indexed(database, text=("word " * 22000))
    run, tools = await research_tools(database, document.project_id)
    async with database.sessions() as session:
        from decisionflow.persistence.models import DocumentChunk

        index = await session.scalar(
            select(DocumentIndex).where(DocumentIndex.document_id == document.id)
        )
        pieces = (
            await session.scalars(
                select(DocumentChunk)
                .where(DocumentChunk.index_id == index.id)
                .order_by(DocumentChunk.position)
            )
        ).all()
    # Explicitly exercise binding two nonadjacent chunks from one source, independent
    # of repeated-text dedup in public retrieval.
    from decisionflow.knowledge.retrieval import RetrievalHit

    selected = [pieces[0], pieces[-1]]
    hits = [
        RetrievalHit(
            document_id=document.id,
            snapshot_id=index.snapshot_id,
            index_id=index.id,
            chunk_id=piece.id,
            filename="notes.md",
            version=1,
            position=piece.position,
            text=piece.text,
            start=piece.start_offset,
            end=piece.end_offset,
            page=piece.page,
            heading=piece.heading,
            score=1,
        )
        for piece in selected
    ]

    async def exact(*args, **kwargs):
        return hits

    tools.retrieval.search = exact
    batch = await tools.collect(
        (KnowledgeRequest(id=uuid4(), tool="retrieve_knowledge", query="word"),), research_round=0
    )
    assert len(batch.evidence) == 2 and len(batch.references) == 1
    snapshots = await tools.snapshots((batch.references[0].id,))
    assert len(snapshots[batch.references[0].id]) > 100000
    assert all(e.excerpt in snapshots[e.source_id] for e in batch.evidence)


@pytest.mark.embeddings
async def test_real_minilm_ranks_labeled_english_corpus(database, request):
    import json
    from pathlib import Path

    from decisionflow.knowledge.embedding_model import LocalEmbedder

    corpus = json.loads(
        (Path(__file__).resolve().parents[1] / "fixtures" / "knowledge_retrieval.json").read_text()
    )
    backend = LocalEmbedder(Path(request.config.getoption("embedding_cache")))
    project = await create_project(database, "Labeled retrieval", "")
    identities = {}
    for key, text in corpus["documents"].items():
        document, _ = await indexed(
            database, project=project.id, key=key, embedder=backend, text=text
        )
        identities[key] = document.id
    service = RetrievalService(database, embedder=backend)
    # Explicit tiny-corpus top-1/recall@3 gates; not a general semantic quality claim.
    top_one = 0
    recall_three = 0
    for query in corpus["queries"]:
        hits = await service.search(project.id, query["text"], top_k=3)
        expected = identities[query["relevant"]]
        top_one += bool(hits and hits[0].document_id == expected)
        recall_three += expected in {hit.document_id for hit in hits}
        assert all(hit.score >= database.settings.knowledge_min_score for hit in hits)
    assert top_one == len(corpus["queries"])
    assert recall_three == len(corpus["queries"])


async def test_document_citation_blocks_lossy_downgrade(database):
    from pathlib import Path

    from alembic import command
    from alembic.config import Config
    from sqlalchemy.exc import DBAPIError

    document, _ = await indexed(database)
    _, tools = await research_tools(database, document.project_id)
    await tools.collect(
        (KnowledgeRequest(id=uuid4(), tool="retrieve_knowledge", query="leases"),), research_round=0
    )
    configuration = Config(str(Path(__file__).resolve().parents[2] / "alembic.ini"))
    with pytest.raises(DBAPIError, match="explicit export/removal"):
        await asyncio.to_thread(command.downgrade, configuration, "0006_document_vectors")
    assert await database.ready()
    async with database.sessions() as session:
        assert await session.scalar(select(func.count()).select_from(Source)) == 1


async def test_pdf_citations_keep_page_and_exact_snapshot_location(database):
    import io

    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

    writer = PdfWriter()
    page = writer.add_blank_page(width=300, height=300)
    page[NameObject("/Resources")] = DictionaryObject(
        {
            NameObject("/Font"): DictionaryObject(
                {
                    NameObject("/F1"): DictionaryObject(
                        {
                            NameObject("/Type"): NameObject("/Font"),
                            NameObject("/Subtype"): NameObject("/Type1"),
                            NameObject("/BaseFont"): NameObject("/Helvetica"),
                        }
                    )
                }
            )
        }
    )
    stream = DecodedStreamObject()
    stream.set_data(b"BT /F1 12 Tf 20 200 Td (Worker lease policy) Tj ET")
    page.replace_contents(stream)
    output = io.BytesIO()
    writer.write(output)

    async def raw():
        yield output.getvalue()

    project = await create_project(database, "PDF citations", "")
    document = await upload(database, project.id, "policy.pdf", "application/pdf", "pdf", raw())
    queue = Queue(database)
    claim = await queue.claim("extract")
    assert await process_claim(queue, claim, lambda c: extract_document(database, c))
    await request_index(database, project.id, document.id)
    claim = await queue.claim("index")
    assert await process_claim(queue, claim, lambda c: index_document(database, c, FakeEmbedder()))
    _, tools = await research_tools(database, project.id)
    batch = await tools.collect(
        (KnowledgeRequest(id=uuid4(), tool="retrieve_knowledge", query="leases"),), research_round=0
    )
    assert batch.evidence[0].locator == "page 1; characters 0:19"
    assert batch.evidence[0].excerpt == "Worker lease policy"
    snapshots = await tools.snapshots((batch.references[0].id,))
    assert snapshots[batch.references[0].id] == "Worker lease policy"


async def test_follow_up_recovers_pinned_citations_and_context_after_collection_crash(
    database, monkeypatch
):
    from datetime import timedelta

    from sqlalchemy import update

    from decisionflow.persistence.models import ConversationTurn, Run
    from decisionflow.services.memory import DecisionInput, MemoryInput, decide, propose
    from decisionflow.workflow.mock import MockResearchRoles

    database.settings = database.settings.model_copy(
        update={"llm_max_input_tokens_per_run": 100000}
    )
    document, _ = await indexed(database)
    project = document.project_id
    memory = await propose(
        database,
        project,
        MemoryInput(id=uuid4(), kind="preference", content="Prefer local PostgreSQL"),
    )
    approval = DecisionInput(decision="approved", actor="test-operator", reason="Reviewed")
    await decide(database, project, memory.id, approval)
    queue = Queue(database)
    first = await submit(
        database, project, "Synthetic first question", "first", workflow="research"
    )
    first_claim = await queue.claim("first-worker")
    assert first_claim
    await process_claim(queue, first_claim, lambda c: execute(database, c, embedder=FakeEmbedder()))
    assert (await read(database, project, first.id))["status"] == "awaiting_review"
    # Phase 4 owns report resolution. Simulate rejection to permit the next turn;
    # this test does not introduce a review API or approve the prior draft.
    async with database.sessions.begin() as session:
        await session.execute(update(Run).where(Run.id == first.id).values(status="rejected"))
    follow = await submit(
        database,
        project,
        "Synthetic follow-up question",
        "follow",
        first.thread_id,
        workflow="research",
    )
    follow_claim = await queue.claim("interrupted-worker")
    assert follow_claim
    original = PersistedResearchTools.collect
    interrupted = False

    async def crash_after_collection(self, requests, *, research_round):
        nonlocal interrupted
        batch = await original(self, requests, research_round=research_round)
        if any(r.tool == "retrieve_knowledge" for r in requests) and not interrupted:
            interrupted = True
            raise RuntimeError("Synthetic crash after durable knowledge collection")
        return batch

    class InspectContext(MockResearchRoles):
        async def invoke(self, role, context, *, repair=False):
            continuity = context["continuity"]
            assert continuity["memories"][0]["id"] == str(memory.id)
            assert continuity["recent_turns"][0]["run_id"] == str(first.id)
            assert continuity["recent_turns"][0]["review_status"] == "rejected"
            return await super().invoke(role, context, repair=repair)

    roles = InspectContext()
    monkeypatch.setattr(PersistedResearchTools, "collect", crash_after_collection)
    with pytest.raises(RuntimeError, match="durable knowledge collection"):
        await execute(database, follow_claim, roles=roles, embedder=FakeEmbedder())
    async with database.sessions() as session:
        collection = await session.scalar(
            select(KnowledgeCollection).where(KnowledgeCollection.run_id == follow.id)
        )
        pinned = collection.payload
        assert await session.scalar(select(func.count()).select_from(ConversationTurn)) == 1
    replacement_doc, _ = await indexed(
        database,
        project=project,
        key="replacement",
        text="New document revision",
        previous=document.id,
    )
    replacement_memory = await propose(
        database,
        project,
        MemoryInput(
            id=uuid4(), kind="preference", content="Prefer SQLite", supersedes_id=memory.id
        ),
    )
    await decide(database, project, replacement_memory.id, approval)
    async with database.sessions.begin() as session:
        await session.execute(
            update(Job)
            .where(Job.id == follow_claim.id)
            .values(lease_expires_at=func.clock_timestamp() - timedelta(seconds=1))
        )
    monkeypatch.setattr(PersistedResearchTools, "collect", original)
    from decisionflow.persistence.database import Database

    restarted = Database(database.settings)
    try:
        replacement_claim = await Queue(restarted).claim("replacement-worker", follow_claim.id)
        assert replacement_claim and replacement_claim.token != follow_claim.token
        await process_claim(
            Queue(restarted),
            replacement_claim,
            lambda c: execute(restarted, c, roles=roles, embedder=FakeEmbedder()),
        )
    finally:
        await restarted.close()
    result = await read(database, project, follow.id)
    assert result["status"] == "awaiting_review", result["stop_reason"]
    report = result["result"]["report"]
    document_ids = {r["document_id"] for r in report["references"] if r["document_id"]}
    assert str(document.id) in document_ids
    assert str(replacement_doc.id) not in document_ids
    assert len(result["usage"]) == 4
    async with database.sessions() as session:
        collection = await session.scalar(
            select(KnowledgeCollection).where(KnowledgeCollection.run_id == follow.id)
        )
        assert collection.payload == pinned
        assert await session.scalar(select(func.count()).select_from(ConversationTurn)) == 2


async def test_real_stdio_tools_share_scope_and_review_provenance(database, monkeypatch):
    from mcp.client import Client

    from decisionflow.knowledge.embedding_model import FINGERPRINT
    from decisionflow.mcp.client import ProjectMCP, verify_listing
    from decisionflow.mcp.contracts import (
        DecisionsResult,
        DocumentResult,
        MCPToolFailure,
        SearchResult,
    )
    from decisionflow.services import reviews
    from decisionflow.worker import serve

    project = await create_project(database, "MCP project", "")
    run = await submit(database, project.id, "MCP question", "stdio", workflow="research")
    scope = ExecutionScope(project_id=project.id, thread_id=run.thread_id, run_id=run.id)
    client = ProjectMCP(database.settings, scope, FINGERPRINT)
    project_args = {"project_id": str(project.id)}
    search = await client.call("search_knowledge_base", {**project_args, "query": "synthetic"})
    assert SearchResult.model_validate(search).hits == ()

    async def reject_local_search(*args, **kwargs):
        pytest.fail("The worker must use the subprocess for production knowledge search")

    monkeypatch.setattr(RetrievalService, "search", reject_local_search)
    await serve(database.settings, asyncio.Event(), once=True)
    async with database.sessions() as session:
        pinned = await session.scalar(
            select(KnowledgeCollection).where(KnowledgeCollection.run_id == run.id)
        )
        assert pinned is not None
        assert pinned.payload == {"evidence": [], "references": [], "errors": []}
    pending = await client.call("list_project_decisions", project_args)
    assert DecisionsResult.model_validate(pending).decisions == ()
    approved = await reviews.submit(
        database,
        project.id,
        run.id,
        "approve",
        reviews.ReviewInput(revision=1, decision="approve"),
    )
    await serve(database.settings, asyncio.Event(), once=True)
    result = await client.call("list_project_decisions", {**project_args, "limit": 1})
    (decision,) = DecisionsResult.model_validate(result).decisions
    assert (decision.run_id, decision.revision, decision.review_id) == (run.id, 1, approved.id)
    page = await client.call("list_project_decisions", {**project_args, "offset": 1})
    assert DecisionsResult.model_validate(page).decisions == ()

    document, _ = await indexed(
        database, project=project.id, text="# Operations\n\n" + "word " * 900
    )
    foreign, _ = await indexed(database)
    args = {**project_args, "document_id": str(document.id), "section": "Operations"}
    result = await client.call("retrieve_document", args)
    excerpt = DocumentResult.model_validate(result)
    assert (excerpt.document_id, excerpt.heading, excerpt.version) == (document.id, "Operations", 1)
    assert excerpt.truncated and len(excerpt.excerpt) == excerpt.end - excerpt.start == 4000
    with pytest.raises(MCPToolFailure, match="policy_denied"):
        await client.call("retrieve_document", {**args, "document_id": str(foreign.id)})
    async with Client(client.parameters, mode="legacy") as raw:
        verify_listing(await raw.list_tools())
        for name, arguments, category in (
            (
                "search_knowledge_base",
                {"project_id": str(foreign.project_id), "query": "synthetic"},
                "policy_denied",
            ),
            ("retrieve_document", {**args, "page": 201}, "invalid_tool"),
        ):
            denied = await raw.session.call_tool(name, arguments)
            assert denied.is_error and denied.content[0].text == category


@pytest.mark.embeddings
async def test_worker_cites_document_retrieved_through_real_mcp(database, request):
    from pathlib import Path

    from decisionflow.knowledge.embedding_model import LocalEmbedder
    from decisionflow.worker import serve

    cache = Path(request.config.getoption("embedding_cache"))
    database.settings = database.settings.model_copy(update={"embedding_cache_directory": cache})
    document, _ = await indexed(
        database,
        text="Synthetic feature",
        embedder=LocalEmbedder(cache),
    )
    run = await submit(
        database, document.project_id, "Synthetic question", "mcp", workflow="research"
    )
    await serve(database.settings, asyncio.Event(), once=True)
    result = await read(database, run.project_id, run.id)
    assert result["status"] == "awaiting_review", result["stop_reason"]
    report = DecisionBrief.model_validate(result["result"]["report"])
    document_ref = next(ref for ref in report.references if ref.document_id == document.id)
    citation = next(item for item in report.evidence if item.source_id == document_ref.id)
    assert citation.excerpt == "Synthetic feature"
