# Safe research collection

Phase 2, Stage 3 implements the graph's research tool interface. The offline demo
still uses fixture tools. Stage 4 connects the persisted tool boundary to the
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

Local knowledge requests return no matches until document retrieval is implemented
in Phase 3. Infrastructure/database errors propagate for recovery; expected policy,
timeout, unavailable-source and unsupported-content errors become tool errors.
Stage 4 wraps research roles with the durable provider budget gate and fences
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
