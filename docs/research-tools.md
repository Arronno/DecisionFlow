# Safe research collection

Phase 2, Stage 3 implements the graph's research tool interface. The offline demo
still uses fixture tools. Phase 2, Stage 4 connects the persisted tool boundary to the
worker and research API with durable provider accounting. No Gemini key is needed
for mock execution or tests.

## Configuration and use

Apply `uv run alembic upgrade head` with the migration administrator connection.
Existing installations using the restricted runtime role should rerun
`init-runtime-role` after migrations if their default table grants were not set up.
Run collection with the restricted application connection.

```dotenv
RESEARCH_ALLOWED_HOSTS=["en.wikipedia.org","docs.python.org"]
RESEARCH_CURATED_URLS=["https://docs.python.org/3/library/asyncio.html"]
RESEARCH_CACHE_SECONDS=3600
RESEARCH_TIMEOUT_SECONDS=15
RESEARCH_MAX_BYTES=1000000
RESEARCH_MAX_CHARACTERS=50000
```

Construct `PersistedResearchTools.from_settings(database, scope, settings)` and pass
it as the graph's `tools` argument. The scope must match an existing run's project
and thread. Models supply fetch/discovery requests, never the authorization scope
or network configuration. Construction performs no network calls.

Discovery matches query words against at most 16 operator-curated URL entries,
returning at most two matches. Wikipedia's fixed public API contributes at most two
article titles. Collection fetches up to four resulting URLs; search snippets do
not become evidence. This is bounded source discovery, not exhaustive web search.
An empty discovery result produces no evidence. Successful sibling sources survive
failures, with a structured request error marking incomplete collection. Curated
matches can still be fetched when the Wikipedia API fails.

## Fetch policy

Every hop requires HTTPS on port 443, an exact allowlisted host, and no URL
credentials. All DNS answers must be public unicast addresses; private, loopback,
link-local, reserved, mapped and transitional IPv6 addresses are rejected. The
request connects to a validated literal IP with the DNS hostname in both Host and
TLS SNI/certificate verification. No second DNS lookup selects the destination.
This follows HTTPX's documented [SNI extension](https://www.python-httpx.org/advanced/extensions/#sni_hostname).
A real-transport test checks the TCP destination and certificate hostname.

Redirects are followed manually, with fresh address validation and a maximum of
three hops. Each hop uses a fresh client, normal TLS certificate validation, no
ambient proxies, no forwarded credentials, no persisted cookies, and no automatic
connection retries. A total timeout includes DNS and streaming. Fetch failures do
not include raw URLs or server response bodies in error messages.

Only HTML/XHTML, plain text, and Markdown with UTF-8 encoding are extracted.
Discovery accepts bounded JSON from the same fetch boundary. Requests ask for
identity encoding and reject compressed responses before reading their body;
this avoids unbounded decompression. PDF extraction belongs to the ingestion phase.
Download bytes and extracted characters are bounded. HTML scripts/styles/templates
are excluded; extraction is intentionally simple and does not render JavaScript.
The stored extracted snapshot can be truncated to the configured character limit.

All returned text is untrusted. Instruction-like text remains data; extraction is
not a prompt-injection defense or semantic fact checker. Tools and project/network
permissions remain enforced outside the model. `research_tool_schemas()` supplies
explicit schemas for LangChain `bind_tools`; `dispatch_tool_calls()` validates the
whole batch before effects, caps calls by the caller's remaining budget, and emits
ToolMessages linked to original call IDs. It starts no autonomous model loop.

## Snapshots, evidence and cache

Sources contain the canonical requested URL (fragment removed), final URL, title,
fetch timestamp, SHA-256 of extracted UTF-8 text, and bounded text. Cache lookup is
by project and canonical URL, with a one-hour default TTL. A refresh creates a new
immutable version, even when the extracted content hash is unchanged. Previously
cited snapshots survive refreshes. A zero TTL disables cross-run cache reuse.

Each run reuses its first snapshot/evidence for a canonical URL on replay, even
after TTL expiry. This preserves citations across checkpoint recovery. Evidence
stores an exact leading excerpt of up to 1,200 characters and a zero-based,
end-exclusive character locator. Relevance starts at zero; collection does not
claim semantic relevance or support. More sophisticated selection is future work.

A project/URL advisory transaction lock serializes concurrent fetches and evidence
creation. Composite foreign keys prevent cross-project source/run references;
unique run/source keys prevent duplicate evidence. Update triggers protect source
and evidence records. Deletion is reserved for explicit maintenance, not research
tools. Content is stored once per source version, outside graph checkpoint state.
Only sources actually attached to the current run can be read by `snapshots()`.

Phase 3, Stage 4 implements local knowledge requests using project-filtered
pgvector retrieval and exact document-snapshot citations. Infrastructure/database errors propagate for recovery; expected policy,
timeout, unavailable-source and unsupported-content errors become tool errors.
Phase 2, Stage 4 wraps research roles with the durable provider budget gate and fences
checkpoint writes against worker lease tokens. Mock semantic assessments in tests establish workflow behavior only.

## Reading order

1. `research/fetch.py`: URL policy, DNS checks, IP pinning, redirects and extraction.
2. `research/tools.py`: scope checks, discovery, snapshot cache and evidence writes.
3. `persistence/models.py` and migration `0003_research_sources.py`: storage constraints.
4. `research/dispatch.py`: LangChain schemas, bounded dispatch and linked results.
5. `tests/unit/test_research_fetch.py`: SSRF, redirects, size/type and TCP/TLS tests.
6. `tests/integration/test_research_sources.py`: replay, cache, concurrency, scope and graph integration.

Tests use fake DNS/HTTP and synthetic credentials. Database tests require the
existing explicit disposable `--integration-db-url` opt-in; none contact Wikipedia
or Gemini.


## Document knowledge and provenance

`knowledge/retrieval.py` performs exact cosine search over compatible ready indexes.
Project filtering applies to documents, indexes, chunks and vector-cache rows.
Explicit document filters are scoped before query inference; unknown/foreign IDs
return 404. Default queries exclude superseded revisions, including when a new
revision has no ready index. Explicit version-specific IDs permit historical reads.
The latest completed compatible index per document is selected, with deterministic
score/ID/position ordering and bounded adjacent/repeated-hit suppression.

`POST /api/v1/projects/{project_id}/knowledge/search` exposes ranked chunks without
creating research evidence. Retrieval limits and the initial 0.30 cosine threshold
are operator settings, not model-generated policy or factual-confidence estimates.
Missing local weights fail clearly; an empty compatible corpus needs no inference.
The API and worker retain one lazy CPU backend each and do not download models.
Native calls obey the existing bounded-batch/serialized-model behavior; a current
native call may finish after async cancellation, without publishing stale evidence.

`PersistedResearchTools` binds retrieved chunks to the authorized run. It checks
stored chunk/index/document/snapshot provenance and exact snapshot ranges before
persisting a document-backed source and evidence. Sources store a scoped snapshot
reference instead of duplicating the full document text; URL sources continue to
store their own bounded snapshot. Document references contain the immutable version's
UUID. Page numbers are one-based and character locators refer to normalized text.
Excerpts longer than 1,200 characters are clipped, with the actual cited end offset.

Knowledge request results and empty results are immutable and replay-stable.
Run/request UUID uniqueness and transaction locks preserve first publication under
concurrency, while worker claims fence knowledge commits. A request UUID cannot
change its query. Multiple queries citing the same run/source/locator reuse its
first evidence ID and ranking score. No semantic verification is inferred from a
retrieval score; the existing verification role remains responsible for assessments.
Successful sibling URL evidence survives known retrieval errors. Unexpected database
or provenance errors propagate for bounded recovery instead of publishing a report.

Final report validation reads only sources attached to the current run, resolving
document snapshots through scoped joins. This supports documents larger than the
100,000-character URL-source cap without copying raw snapshots into graph state.
Old document versions stay readable for existing reports after revision/index changes.
Migration 0007 refuses downgrade while document-backed sources exist, since the
older schema cannot represent those citations; explicit data export/removal is a
maintenance decision. No automatic deletion or history rewriting is performed.

Reading order: `knowledge/retrieval.py`, `api/knowledge.py`,
`research/tools.py` (`_knowledge` and `snapshots`), migration
`0007_knowledge_retrieval.py`, then `tests/integration/test_knowledge_retrieval.py`.
The integration suite covers SQL scope/revision rules, real CPU ranking, empty-result
pinning, concurrent evidence reuse, PDF locators, large snapshots and report linkage.
