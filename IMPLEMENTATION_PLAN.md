# DecisionFlow implementation plan

Status: approved by the user; package management amended to uv.

Prepared: 2026-11-11. This document is the planning deliverable only. Version and model availability must be rechecked when implementation begins.

## 1. Scope and critical assessment

Build a production-oriented, single-developer portfolio application that converts a research question into an evidence-linked decision brief. Preserve the mandatory Python, Gemini, LangChain, LangGraph, MCP, FastAPI, PostgreSQL/pgvector, SQLAlchemy/Alembic, pytest, Docker, Codespaces, and GitHub Actions stack.

The first complete release supports one trusted operator, multiple projects, project-scoped conversation threads, English documents, bounded research, durable workflow execution, human review, and local draft tickets. No frontend is required. It demonstrates explicit agent orchestration rather than deploying six independent agent services.

### Assumptions and boundaries

- Local/Codespaces development uses private forwarded ports. A configurable operator API token protects API endpoints other than minimal health checks; project scoping is enforced in every query. Full multi-user accounts, RBAC, and public deployment are deferred.
- Research covers user-provided URLs, curated official documentation indexes, and selected public APIs, initially Wikipedia's public API for discovery. No promise of exhaustive internet coverage. If evidence is inadequate, ask for sources or return an insufficient-evidence report.
- Documents are English Markdown, UTF-8 TXT, and text-based PDF. Scanned PDFs receive a clear unsupported/OCR-required error. No OCR or browser automation initially.
- Human approval accepts a report revision and explicitly selected memories/tickets. Rejected reports remain auditable. Approval does not authorize external publishing.
- Tickets are PostgreSQL draft records with optional Markdown export. No GitHub issue publisher or other external write tool is included in release one.
- Gemini availability and quotas depend on the Google account/project and region. No billing activation or paid API fallback is required or performed.
- Codespaces hosting itself has GitHub usage allowances; this plan requires no paid cloud infrastructure but cannot guarantee unlimited free Codespaces time.
- Estimates: five milestones, approximately 20–30 focused developer days including tests/documentation. Reassess after each milestone; reliability is included throughout rather than postponed to the last phase.

### Complexity deliberately avoided

No Redis, Celery, Kubernetes, separate vector service, LangGraph hosted platform, paid tracing service, autonomous code execution, or generic plugin framework. Use small concrete services and shared business functions; introduce interfaces only at the LLM, research, and embedding boundaries where offline testing requires substitution.

## 2. Proposed architecture

A modular Python package runs as an API process, a worker process, and an optional MCP process. PostgreSQL is the only durable infrastructure dependency. Docker Compose defines these services. Development commands run in the host terminal, with an opt-in localhost port mapping for database access.

```mermaid
flowchart TD
    U[REST client / OpenAPI] --> API[FastAPI: validation, auth, projects, runs, review]
    API --> DB[(PostgreSQL + pgvector)]
    W[Worker: durable job claims and recovery] --> DB
    W --> G[LangGraph workflow]
    G --> L[LangChain Gemini adapter + quota gate]
    L --> GEM[Gemini Developer API: free-tier key]
    G --> R[Research: curated discovery + safe URL fetch]
    G --> K[Knowledge and memory retrieval]
    K --> DB
    G --> MC[Official MCP SDK client]
    MC --> MS[Local MCP server: allowlisted tools]
    MS --> S[Shared knowledge / decision / ticket services]
    S --> DB
    I[Document ingestion job] --> E[CPU embeddings: FastEmbed / ONNX]
    W --> I
    E --> DB
    G --> CP[PostgreSQL LangGraph checkpointer]
    CP --> DB
```

### Ownership and boundaries

| Layer | Responsibilities |
| --- | --- |
| API | Pydantic schemas, operator authentication, project ownership checks, HTTP errors, enqueueing, status/report/review reads and writes |
| Services | Runs, documents, retrieval, memory, reviews, tickets; transaction boundaries and idempotency |
| Workflow | Typed state, explicit nodes/edges, branching, bounded repair, interrupts and resume |
| Integrations | Gemini calls, HTTP research, embeddings, MCP discovery/execution |
| Persistence | SQLAlchemy entities/queries, Alembic migrations, queue/lease logic, LangGraph checkpoint connection management |

API requests enqueue work and return promptly. Do not use FastAPI BackgroundTasks for durable workflows. A PostgreSQL jobs table supports both ingestion and runs, using short `FOR UPDATE SKIP LOCKED` claim transactions, a lease, heartbeat, bounded attempts, and recovery of expired claims. Never keep a transaction or row lock open during LLM/network calls. Initially run one worker with one active workflow, and allow bounded parallel HTTP/retrieval tasks inside that workflow.

Every job has a stable deduplication key. The same thread permits only one active run, enforced in PostgreSQL. A recovering worker must hold a fresh lease before executing another node. Side effects are protected by unique operation keys and transactional writes; checkpoint replay can repeat a model request after a crash, so exactly-once remote LLM invocation is not promised. Reserve call budget before dispatch; ambiguous attempts remain counted.

## 3. Gemini integration and dependency baseline

### Model and provider decision

Proposed default: `GEMINI_MODEL=gemini-3.6-flash`. Google's current model page labels it stable and supports function calling and structured outputs; its Standard pricing table lists free-tier text input/output. Revalidate this selection at Phase 1. Use `ChatGoogleGenerativeAI` with the Developer API backend explicitly selected and `GEMINI_API_KEY` passed explicitly; do not allow ambient Vertex/cloud credentials to switch providers. Temperature is low and configurable; output/thinking limits use model-supported options.

No Google Search grounding, paid server-side tools, paid model fallback, or billing setup. The app cannot prove an arbitrary supplied key is unbilled; documentation must tell the operator to use a non-billing-enabled AI Studio project. Model allowlisting reduces configuration mistakes but does not verify the provider's billing state.

Provide `LLM_MODE=mock|gemini`. Tests default to mock and reject unexpected external HTTP calls. Demo instructions start with mock mode. One explicitly enabled live smoke command validates key/model access, structured output, and tool calling; it consumes quota and never runs in normal CI.

### Dependency candidates

Public PyPI metadata checked on 2026-11-11. These are candidate exact versions, not a claim that the complete environment has already been resolved or tested. Phase 1 must resolve them together on Python 3.12, run `uv pip check`, import/capability tests, and commit an exact transitive lock with hashes before calling compatibility verified. If a constraint conflicts, choose the newest compatible stable patch and record the reason. No preview packages or unbounded production installs.

| Package / runtime | Candidate | Purpose |
| --- | --- | --- |
| Python | 3.12.x | Fixed development/CI/runtime minor; 3.13+ compatibility is optional initially |
| langchain | 1.4.10 | Messages, tool schemas, model integration primitives |
| langgraph | 1.2.20 | Explicit state graph |
| langchain-google-genai | 4.4.3 | Gemini Developer API integration |
| langgraph-checkpoint-postgres | 3.2.0 | Async PostgreSQL checkpoints |
| mcp | 2.3.0 | Official SDK; use v2 APIs and documentation |
| fastapi | 0.162.4 | REST/OpenAPI |
| pydantic / pydantic-settings | 2.14.3 / 2.16.2 | Schemas and environment config |
| SQLAlchemy / Alembic | 2.1.8 / 1.20.1 | Async ORM and application migrations |
| psycopg | 3.3.8, binary + pool extras | One PostgreSQL driver for ORM/checkpoints |
| pgvector | 0.5.1 | SQLAlchemy vector types/operators |
| fastembed | 0.9.1 | CPU ONNX embedding inference |
| pypdf | 7.0.1 | PDF text extraction |
| httpx | 0.28.1 | Async research HTTP and API tests |
| pytest / pytest-asyncio | 9.2.0 / 1.4.1.post1 | Offline tests |
| Ruff | 0.17.4 | Formatting and linting |
| PostgreSQL / pgvector extension | PostgreSQL 17 / supported 0.8.x image | Pin verified image digest during setup |

Additional small dependencies: Uvicorn, python-multipart for bounded uploads, BeautifulSoup4 for HTML text extraction, jsonschema for discovered MCP input validation, and mypy for core typing. Select stable compatible versions in the same lock resolution. Use Python logging with a small JSON formatter and asyncio-based retry/limiter code; no extra logging or retry framework required. Use uv for Python/package management, a committed uv.lock, and development dependency groups in pyproject.toml. Use uv sync --locked in development/CI and uv sync --locked --no-dev for runtime images. Avoid PyTorch and sentence-transformers runtime installation.

### Quota policy

All Gemini traffic passes through one budget/rate gate. Conservative proposed application defaults, not advertised provider quotas:

| Setting | Proposed default |
| --- | --- |
| Active workflows | 1 |
| Concurrent Gemini requests | 1 |
| Application requests/minute | 4, configurable to the account's lower limit |
| Application estimated input tokens/minute | 20,000, configurable |
| Physical provider attempts/run | 12, including retries/repair/summarization |
| Total estimated tokens/run | 60,000 input + reserved output/thinking allowance |
| Maximum output/call | 2,500 tokens, synthesis up to 4,000 within run budget |
| Research repair cycles | 1 |
| Human revision cycles/run | 2, sharing the original run budget |
| Request timeout | 60 seconds |
| Retry policy | At most 2 retries, only while budgets/deadline allow |
| Automatic active-work deadline | 10 minutes, excluding human/quota pauses |

Typical successful runs target four model calls: plan, analysis, semantic verification, synthesis. Research tool requests are emitted in the plan; most research/retrieval work uses no model call. One optional follow-up tool-selection call demonstrates conversational tool calling when needed. Summarization is conditional and charged to the same budget.

Track model, node, physical attempt, timestamps, latency, outcome, reported input/output/cache/thinking token usage where supplied, and estimated usage when absent. Do not invent missing usage or claim exact billing estimates. Persist reservations so resume/retry cannot reset the cap. Disable overlapping SDK retries where supported to avoid hidden retry multiplication; verify this with mocked transport tests.

Handle transient 429/5xx/timeouts with exponential backoff plus jitter and provider Retry-After/retry metadata. Treat daily quota exhaustion as `paused_quota`, persist `next_retry_at` when known, and require a deliberate resume or bounded scheduled retry. Unknown quota failures get bounded retries then pause. Never loop until quota returns or switch to paid services. Limits are per Google project, so other clients using that project can still cause 429s.

## 4. LangGraph state and execution

### Typed state schema

Use a TypedDict graph state with Pydantic-validated nested records. Persist schema and prompt versions for migration/audit. Store large source text/chunks in PostgreSQL and checkpoint references plus small excerpts.

| Field | Type / role |
| --- | --- |
| schema_version | Integer |
| project_id, thread_id, run_id | UUIDs; immutable execution scope |
| question, turn_id | Current question and conversation turn reference |
| conversation_summary, recent_messages | Bounded summary and recent model-compatible messages |
| memory_refs | Approved project memory IDs and short selected excerpts |
| plan | ResearchPlan: objectives, alternatives, typed tool requests, completion criteria |
| evidence | ID-keyed EvidenceRef map: source/chunk IDs, excerpt, locator, relevance, retrieval time |
| research_errors | Structured failures and coverage gaps, no stack traces in prompts |
| analysis | Alternatives, criteria, feasibility, assumptions, claims and proposed recommendation |
| verification | Claim assessments, contradictions, unsupported critical claims, next research tasks |
| report_id, report_revision | Durable decision brief reference and immutable revision number |
| review | Decision, reviewer feedback, expected report revision and selected promotions |
| budget_snapshot | Read-only view of durable reservations/usage; database is authoritative |
| research_round, revision_round | Explicit bounded counters |
| status, stop_reason | Workflow outcome and structured termination reason |

Parallel branches update separate channels (`external_evidence`, `knowledge_evidence`); a deterministic join normalizes these into the evidence map. Reducers merge by stable ID, deduplicate, and order predictably rather than appending unbounded lists. Branch-local errors cannot overwrite other branch results. No arbitrary Python objects, raw ORM instances, credentials, or database connections in state.

### Graph

```mermaid
flowchart TD
    S[START] --> C[Load context + validate budget]
    C --> P[Planner: structured research/tool plan]
    P --> R[Research: validate and execute external tool requests]
    P --> K[Knowledge retrieval + approved memory]
    R --> J[Join and prioritize evidence]
    K --> J
    J --> A[Analysis: alternatives, claims, feasibility]
    A --> V[Verification: deterministic checks + semantic review]
    V --> Q{Evidence sufficient?}
    Q -->|repair useful and budget available| R2[Targeted research + knowledge retrieval]
    R2 --> J
    Q -->|sufficient| Y[Synthesis: structured report]
    Q -->|unsupported critical claims / budget exhausted| Y
    Y --> D[Deterministic report/citation validation]
    D --> H[Persist report revision + interrupt for human review]
    H --> T{Review command}
    T -->|approve| M[Promote selected memories + create local ticket drafts]
    M --> E[END approved]
    T -->|reject| X[END rejected]
    T -->|revise within limits| A
```

Every node checks cancellation, deadline, lease, and relevant budget before expensive work. Validation failures permit at most one schema-repair model attempt if budget remains; otherwise emit a structured failure. Unexpected infrastructure failures are retried by the job policy, not blindly transformed into evidence.

Planner, analysis, semantic verification, and synthesis are distinct LLM roles sharing one configured model and explicit prompt templates. Knowledge retrieval, source collection, citation resolution, ticket persistence, routing, and budget accounting are deterministic. Research supports actual LangChain tool binding: allowlisted model tool calls are validated and executed by a bounded dispatcher, with tool responses linked to call IDs; no general autonomous inner agent loop.

Verification separates `supported`, `unsupported`, `contradicted`, and `uncertain` claims. A citation must resolve to a stored source excerpt; semantic support is separately assessed. Citation presence alone never marks a claim true. External claims require evidence; assumptions and recommendations are labeled as reasoning. Same-model semantic review can miss errors and is not independent fact-checking. Unsupported critical premises force an `insufficient_evidence` recommendation/abstention, not a confident recommendation. After synthesis, deterministic checks reject missing/invalid citations and unsupported recommendation dependencies before human review.

Compile with a PostgreSQL async checkpointer from the start; Phase 3 adds richer continuity/context behavior and recovery coverage. Use `interrupt()` in a dedicated review node and resume with `Command(resume=...)` using the same stable graph thread identifier. Isolate operations that may replay from interrupt handling; ticket/memory writes occur afterward and are idempotent. Review interrupts do not consume a worker lease while waiting.

## 5. Database design

Use UUID primary keys, UTC timestamps, explicit foreign keys/indexes, schema-versioned JSONB for structured artifacts, and application-level project filtering. Prefer relational columns for identities/statuses and JSONB for evolving validated report/plan bodies.

| Entity | Key data and relationships |
| --- | --- |
| projects | Name, description, created_at; parent of scoped data |
| threads | project_id, title, bounded summary, summary version; one conversation |
| messages | thread_id, role, content, run_id, ordering; complete history stored outside prompts |
| runs | project_id, thread_id, question, status, graph/prompt/config versions, counters, deadline, last error; immutable effective config excluding secrets |
| jobs | Type, run/document reference, dedup key, status, lease owner/expiry, attempts, available_at |
| run_events | run_id, sequence, event type, timestamp, safe structured metadata; operational audit |
| documents | project_id, filename, MIME, content hash, version, extraction status, embedding config |
| document_chunks | document_id, chunk index, text, page/section/offset locator, normalized vector(384) |
| sources | project_id, canonical/final URL or document reference, title, fetched_at, content hash, bounded extracted snapshot |
| evidence | run_id, source/chunk reference, exact excerpt and locator, retrieval method/score |
| report_revisions | run_id, revision, Pydantic-validated JSONB brief, rendered Markdown, evidence manifest |
| reviews | run_id, report_revision, decision, feedback, idempotency key, reviewed_at |
| memories | project_id, type, content, vector(384), originating report/evidence, approval reference, status, superseded_by |
| draft_tickets | project_id, report revision, stable operation key, title, body, acceptance criteria, dependency IDs, draft status |
| llm_attempts | run/node/attempt identity, reserved/actual tokens, model, outcome, latency; no full prompts by default |
| quota_windows | Shared limiter reservations by configured provider-project label; no secret API keys |

Relationships: project → threads → messages/runs; run → evidence/reports/reviews/attempts; document → chunks; report → approved memories/tickets. Foreign-key constraints or scoped service checks prevent cross-project references. Unique keys prevent duplicate chunks, duplicate review application, duplicate tickets, and duplicate active runs on a thread. Preserve historical source snapshots used by reports, even if a newer document revision is ingested. Deletion/retention is a documented maintenance operation, not an autonomous agent capability.

LangGraph owns its checkpoint tables in a separate schema. Alembic owns application schema and `CREATE EXTENSION vector`; a one-shot initialization command invokes the checkpointer's supported setup routine. API and worker startup validate schema readiness rather than racing migrations. Small separate ORM/checkpointer pools share an explicit total connection budget.

Start exact cosine search with project/document filters; add HNSW only when measured corpus size/latency justifies it. This keeps a small corpus simple and retrieval tests deterministic.

## 6. Knowledge ingestion and retrieval

1. Validate extension, actual file signature, size (default 10 MB), page count (200), and extracted-text limit. Use generated storage names; never trust uploaded paths.
2. Persist document metadata and a bounded local staging file in a Docker volume; enqueue ingestion and return 202 with document/job status. Retain normalized extracted text in PostgreSQL; raw files can be removed after successful extraction according to documented retention.
3. Extract Markdown/TXT/PDF text in a bounded worker process with time/memory controls. Reject encrypted/scanned/empty PDFs clearly. Escape document text in rendered reports; never execute embedded content.
4. Normalize whitespace while retaining source page/heading offsets. Split into approximately 180–220 embedding-model tokens with 30-token overlap, respecting the model's 256-token input size. Larger report context excerpts can combine adjacent chunks under the separate prompt budget.
5. Use FastEmbed's CPU ONNX implementation of `sentence-transformers/all-MiniLM-L6-v2`, 384 dimensions. Validate support and tokenizer behavior against the pinned FastEmbed version in Phase 3. Download once to a cached volume with a pinned model revision/checksum; never require a Gemini embedding call.
6. Batch small embedding requests with one or two CPU threads; lazily load one model in the worker. Mark embedding model/revision/dimension on each document and refuse mixed-model vector comparison. Re-embedding uses a new version rather than silently mixing spaces.
7. Store chunks/vectors transactionally, deduplicate by project/content hash/model/chunk index, and expose status/failure details.
8. Retrieve project-filtered top-k results (default 6), deduplicate adjacent chunks, apply a documented relevance threshold, and return scores plus exact citations. Similarity scores are retrieval rankings, not probabilities or factual confidence.

Use SQLAlchemy/pgvector directly rather than a second vector-store abstraction. Optional PostgreSQL full-text matching can improve exact product names if evaluation warrants it; defer reranking models. Include sample architecture notes, constraints, prior decisions, and a small labeled query-to-document retrieval set.

## 7. Context and memory

Maintain four separate concepts: raw messages, bounded conversation summary, approved reusable memory, and run-specific evidence/workflow state.

- Short-term: PostgreSQL checkpoints plus message history enable continuity, pause/resume, and crash recovery. Thread IDs must belong to the requested project.
- Long-term: only explicitly approved decisions, preferences, reusable research summaries, and historical recommendations become active memories. Rejected/unreviewed reports remain stored but excluded from memory retrieval.
- Memory provenance includes source report/evidence, approval, timestamps, and supersession. New contradictory preferences supersede old versions after approval; do not overwrite history or promote scraped text into user preferences.
- Retrieval combines relevant memories with current question/context, with source freshness and project applicability recorded. Old research is not silently represented as freshly verified evidence.
- Prompt assembly prioritizes system policy/current request, selected approved preferences, evidence, summary, and recent messages. Default input target is 12,000 tokens/call, adjustable within the run budget.
- Keep the latest four complete user/assistant turns and a summary up to roughly 1,000 tokens. Summarize older turns only when a threshold is crossed; preserve outstanding constraints, uncertainty, and evidence IDs. Do not separate tool calls from required tool responses.
- Use local conservative token estimation calibrated against provider usage, mark estimates, and reserve output/thinking space. Avoid quota-consuming token-count requests on every node.
- Hard limits apply to messages, excerpts, tool results, and checkpoint payloads. Durable raw history remains available without being reinserted into every prompt. Compression is a convenience, never the sole source of approved requirements.

## 8. MCP client and server

Use the official `mcp` Python SDK v2. The first required transport is stdio: the worker launches the installed Python interpreter with `-I -m decisionflow.mcp.server` and a minimized environment. This works inside Codespaces, avoids another exposed port, and supports real discovery/execution integration tests. Keep stdout exclusively for protocol traffic; logs go to stderr.

Expose four typed tools delegating to the same application services used by the API:

| Tool | Inputs | Behavior |
| --- | --- | --- |
| search_knowledge_base | project scope, query, bounded limit | Return chunk IDs, excerpts, source locators, similarity |
| retrieve_document | authorized document ID, optional page/section | Return a bounded document excerpt and metadata |
| list_project_decisions | project scope, bounded pagination | Return approved decisions and provenance |
| create_draft_ticket | approved report reference, title/body/criteria, operation key | Persist local draft; never publish externally |

The client initializes the session, lists tools, validates advertised schemas, and maps only expected names/schemas into LangChain tool definitions. Validate inputs with JSON Schema and server-side Pydantic, validate structured results, and translate protocol/timeouts/tool errors into typed workflow outcomes. Limit result sizes, concurrency, deadlines, and tool calls (default 8 per run). MCP tool permissions are enforced locally; tool annotations are informational, not an authorization boundary.

For stdio, the launcher binds the server process to the current authorized project/run and configured database identity; model-supplied IDs cannot widen this scope. Only preconfigured commands are allowed; no model-selected executables, server URLs, or environment. Ticket creation checks persisted report approval at execution time, including when invoked by another MCP host. Client shutdown/cancellation must close sessions and reap subprocesses.

Streamable HTTP is an optional follow-up demonstration if time permits, using a private/internal binding, token validation, host/origin checks, and scoped authorization. It is not needed to meet the working transport acceptance criterion. External MCP connections and external writes are disabled by default. A future external write adapter would need per-action approval bound to exact payload/hash and an auditable resume step; report approval alone is insufficient.

## 9. REST contracts and reports

All protected routes use operator-token authentication, request IDs, Pydantic input bounds, scoped database dependencies, and structured errors `{code, message, request_id, details}` with safe details only. Propagate request/run IDs into worker logs. Use versioned `/api/v1` routes; `/health` remains available as requested.

| Endpoint | Result |
| --- | --- |
| POST /api/v1/projects | 201 project |
| POST /api/v1/projects/{id}/threads | 201 conversation thread |
| POST /api/v1/projects/{id}/documents | 202 queued ingestion; document/job IDs |
| GET /api/v1/projects/{id}/documents/{document_id} | 200 ingestion status and metadata |
| POST /api/v1/runs | 202 run ID/status; project, question, optional thread and source URLs |
| GET /api/v1/runs/{id} | 200 status, stage, usage, errors, next retry/review information |
| GET /api/v1/runs/{id}/report | 200 latest report/revision or explicit requested revision; 409 if unavailable |
| POST /api/v1/runs/{id}/review | 202 accepted review/resume job; approve/reject/revise with revision and feedback |
| POST /api/v1/runs/{id}/resume | 202 manual retry for resumable quota/interruption states; same budget |
| POST /api/v1/runs/{id}/cancel | 202 cooperative cancellation |
| GET /health | 200 minimal process liveness |
| GET /health/ready | 200 or 503 database/schema readiness; no Gemini request |

Create/review/resume support idempotency keys. Concurrent thread submission or stale review returns 409; invalid request 422, unauthorized 401, missing scoped resource 404, oversized upload 413, dependency unavailability 503. Review must match the exact stored report revision and current waiting state; approving an old draft is impossible. Polling is adequate initially; streaming/SSE can wait.

Statuses: queued, running, awaiting_review, paused_quota, approved, rejected, failed, cancelled. Coverage/outcome (`complete`, `partial`, `insufficient_evidence`) is separate from execution status. New conversation questions create new runs on the same thread; revision resumes the current run without resetting its budget.

DecisionBrief includes executive summary; question/scope/as-of date; findings with claim/evidence IDs; alternatives and pros/cons/tradeoffs; feasibility; risks/uncertainties; recommendation or explicit abstention and supporting premises; implementation steps; proposed tickets with acceptance criteria/dependencies; references; coverage limitations; usage metadata. Store validated JSON as canonical and render Markdown deterministically. Proposed tickets are part of the draft; approval materializes selected local tickets through MCP. A partial report can be reviewed but cannot silently turn unresolved critical claims into a recommended decision.

## 10. Reliability and security details

- Apply bounded timeouts and response sizes to LLM, MCP, database, and research operations; cancel sibling work appropriately. One failed research source should preserve successful evidence and expose coverage gaps.
- SSRF protection is centralized in the fetch service: HTTPS only by default, ports restricted, no URL credentials, no localhost/private/link-local/reserved IPv4/IPv6 or cloud metadata addresses. Resolve and validate all addresses; connect to the validated address with correct Host/TLS hostname, or use an equivalently tested resolver/transport to prevent DNS rebinding. Revalidate each redirect and limit redirects. Block unsafe schemes and cross-boundary redirects; do not merely validate the initial hostname.
- External research initially uses an operator-controlled domain allowlist plus vetted API hosts. User URLs outside it fail clearly pending operator configuration; models cannot change the allowlist. No cookies, ambient proxy credentials, or authorization headers are forwarded to research URLs.
- Bound decompressed bytes, content types, download time, extracted text size, and PDF CPU/memory. Respect endpoint terms/rate limits and cache by canonical URL/content hash.
- Retrieved text is untrusted data, clearly delimited and never inserted into system policy. Filter obvious instruction attacks for diagnostics, but do not claim text filtering guarantees prompt-injection prevention. Enforce tool allowlists, project scope, permissions, and network policy outside the model. Add adversarial-document tests.
- Secrets come only from environment/Codespaces secrets. `.env.example` contains placeholders; `.env`, uploads, logs, and model caches are ignored. Redact secrets and sensitive query parameters from logs; prompts/document contents are not logged by default. Only selected excerpts are sent to Gemini. Document free-tier provider data handling and use synthetic/nonconfidential sample data.
- Bind services privately; no public unauthenticated MCP/database ports. CORS is closed by default. Use parameterized SQL; escape exported Markdown/HTML where relevant.
- Configure job retry limits, total run call limits, tool limits, repair counters, and a graph recursion limit as independent safeguards. Circuit-break repeated provider outages with a short cooldown and clear resumable status.
- Operational logs cover transitions, latency, error categories, leases, and quota use. Expose safe usage through run status and a small CLI diagnostic; no mandatory telemetry SaaS.

## 11. Repository layout

```text
DecisionFlow/
├── IMPLEMENTATION_PLAN.md
├── README.md
├── pyproject.toml
├── uv.lock
├── .env.example
├── .gitignore
├── Dockerfile
├── compose.yaml
├── .github/workflows/ci.yml
├── alembic.ini
├── migrations/
├── src/decisionflow/
│   ├── config.py
│   ├── logging.py
│   ├── cli.py
│   ├── api/                 # app, routes, dependencies, HTTP schemas/errors
│   ├── domain/              # shared plan/report/evidence/review schemas
│   ├── services/            # documents, retrieval, memory, runs, reviews, tickets
│   ├── workflow/            # state, graph, nodes, prompts, context, routing
│   ├── integrations/
│   │   ├── gemini.py
│   │   ├── embeddings.py
│   │   └── research/        # discovery, fetch policy, extraction
│   ├── persistence/         # engine, models, scoped queries, checkpoints, queue
│   ├── mcp/                # server, client, tool definitions/permissions
│   └── worker.py
├── tests/
│   ├── unit/
│   ├── integration/
│   ├── workflow/
│   ├── smoke/
│   └── fixtures/
├── examples/                # documents, requests, mock reports, review walkthrough
└── docs/
    ├── architecture.md
    ├── operations.md
    ├── tradeoffs.md
    ├── evaluation.md
    └── adr/
```

Do not create empty abstractions for every file in advance; add modules with their milestone functionality.

## 12. Implementation milestones and acceptance gates

### Phase 1 — Foundation (4–5 days)

Tasks:
1. Resolve compatible dependencies on Python 3.12, commit locks; configure Ruff, focused mypy, pytest markers, and build packaging.
2. Add non-root runtime Dockerfile, Compose PostgreSQL/pgvector with health check/volume, private ports, and resource-conscious defaults.
3. Add settings validation, safe env example, JSON logging/request IDs, operator authentication, FastAPI factory and health routes.
4. Initialize SQLAlchemy/Alembic, project/thread/run/job/usage tables, checkpoint schema setup, and worker claim/lease foundation.
5. Add Gemini/mock adapters, physical-attempt accounting, timeouts, retry gate, configurable model, and a manual live diagnostic.
6. Start CI with formatting/lint/types/unit and database migration checks; no real key.

Acceptance:
- Clean Codespace can install locked dependencies, run migrations and start API/worker/database using documented commands.
- API creates a project; a minimal diagnostic run invokes mock Gemini and persists status/usage. Explicit live smoke successfully invokes configured Gemini when the user supplies a free-tier key.
- Missing keys/config fail safely; mock mode needs no key. `uv pip check`, imports, tool binding and structured-output adapter tests pass.
- No application code exists before plan approval; this gate begins only afterward.

### Phase 2 — Agent orchestration (5–6 days)

Tasks:
1. Define Pydantic research plan, evidence, analysis, verification, DecisionBrief and typed graph state.
2. Implement planner, deterministic research, analysis, verification, synthesis and post-synthesis validation nodes with explicit branches/reducers.
3. Add safe URL fetching, curated source discovery, canonical sources/snapshots, bounded LangChain tool calling, and source caching.
4. Add durable worker execution, checkpointed stage transitions, status/report endpoints and budgets.
5. Add insufficient-evidence behavior, bounded targeted repair, and mock complete/partial/contradictory workflows.

Acceptance:
- A question plus curated/public URLs produces a structured brief with resolvable evidence references.
- Graph tests demonstrate parallel research/retrieval placeholder join, conditional repair, abstention, timeout handling and loop termination.
- Typical successful fixture uses four planned model calls; any extra tool/schema repair calls are visible and bounded.
- Killing/restarting the worker preserves queued work and completed checkpoints; duplicate claims do not duplicate local effects.

### Phase 3 — Knowledge and memory (5–7 days)

Tasks:
1. Add document/chunk/source/memory migrations and async ingestion status endpoints.
2. Implement bounded Markdown/TXT/PDF extraction, tokenizer-aware chunking, cached local embeddings, and project-filtered pgvector retrieval.
3. Replace retrieval placeholder with knowledge branch, include source locators and memory provenance.
4. Add approved-memory service, summary/version storage, context budgeting and compression triggers.
5. Extend checkpoint recovery to multi-turn conversations and stale lease handling; add labeled retrieval fixtures.

Acceptance:
- Each supported document format can be ingested and queried; PDFs cite page numbers; invalid/scanned/oversized inputs fail clearly.
- At least 8 of 10 labeled sample queries retrieve an expected chunk in top 5; report the small evaluation set and limitations.
- A new run on an existing thread retains approved preferences/decisions after process restart, with no cross-project leakage.
- Context remains below configured budgets in a long-conversation fixture; changing embedding versions requires deliberate re-embedding.
- Measure memory/CPU on a 2-core/8-GB Codespace; target full stack peak below 6 GB, tune batches/pools/threads if exceeded.

### Phase 4 — MCP and human approval (3–5 days)

Tasks:
1. Implement official-SDK stdio server and client, discovery, schema mapping, structured results and permission checks.
2. Expose knowledge/document/decision tools; route a real workflow through MCP retrieval rather than merely testing isolated endpoints.
3. Add report review interrupts/resume, revision checks, review history and explicit approve/reject/revise semantics.
4. Materialize approved local ticket drafts via MCP with deterministic idempotency keys; promote only selected memories.
5. Add subprocess lifecycle, timeout, malformed response and unauthorized invocation tests.

Acceptance:
- Real stdio client discovers and executes all four server tools in integration tests inside Codespaces.
- Workflow pauses for review without occupying a worker, survives API/worker restart, and resumes on the same graph state.
- Stale/double review cannot approve the wrong revision or duplicate tickets/memories.
- Ticket creation before approval and cross-project tool calls are denied; no external issue is published.

### Phase 5 — Reliability and portfolio polish (3–7 days)

Tasks:
1. Complete recovery, quota-pause, cancellation, race, timeout, source-verification and adversarial security test coverage.
2. Add safe diagnostics, dependency scanning in CI, database health/runbook and backup/restore instructions.
3. Finalize README, architecture diagram, ADRs, curl/OpenAPI examples, sample reports and mock/live demo paths.
4. Rebuild from a clean Codespace/container, verify migrations, run evaluation and document measured resource/call usage.
5. Add GitHub Actions build/test checks; build container on CI. Deployment is documented/manual, not automatic paid hosting.

Acceptance:
- All ten user acceptance criteria pass through a documented demo and traceable automated tests.
- Normal test/CI execution uses no Gemini quota and no paid services.
- Formatting/lint/type checks, unit tests, real PostgreSQL/pgvector integration tests, actual MCP transport tests and Docker build pass.
- User can reproduce question → evidence → report → review → tickets → later context-aware question entirely in Codespaces.

## 13. Test matrix and CI

| Area | Required checks |
| --- | --- |
| Core/schema | Configuration bounds, report validation, citation locators, project scoping, context truncation |
| Gemini mock | Tool-call messages, structured responses, usage missing/present, 429 metadata, 5xx, timeout, cancellation, SDK retry accounting |
| Graph | Node contracts, branch reducer determinism, join, repair/abstention, budget/deadline stops, interrupt/revision routing |
| API | Auth, statuses, idempotency, validation, ingestion polling, stale review conflict, scoped resources |
| Database | Real PostgreSQL + vector extension; Alembic upgrade on clean DB, constraints, cosine search and concurrency |
| Memory | Approval-only retrieval, supersession, multi-turn continuity and project isolation after restart |
| Recovery | Stop worker after checkpoint/side-effect and reclaim expired lease; maintain counters, avoid duplicate tickets; checkpoint/metadata reconciliation |
| MCP | Actual stdio process discovery/call/results/errors, invalid parameters, server crash, permissions and cleanup |
| Research security | Private IPv4/IPv6, DNS rebinding, redirect targets, oversized/compressed bodies, HTML/PDF attacks, injected instructions |
| Retrieval/evidence | Known source matches, contradictory claims, irrelevant citations, missing sources, source failure and abstention |
| Optional live smoke | Explicit opt-in, supplied Gemini key, one small structured/tool-capability scenario, maximum 2 attempts |

Use injected clocks, sleepers, random jitter and transports for deterministic retry tests. Database tests use real PostgreSQL rather than SQLite. Mock embeddings cover most logic tests; one explicit cached-model integration suite validates actual dimensions/retrieval without LLM calls. Default local tests require no external network beyond the local database/MCP processes. CI may download pinned packages/model artifacts during setup; it never calls Gemini.

CI stages: locked install and dependency check; Ruff format/check and mypy; unit tests; PostgreSQL/pgvector + migrations + integration/workflow/MCP tests; package/container build. Run a compact cached embedding evaluation in CI or a separately named job. Use permissions-minimal GitHub Actions, pinned action revisions, no secrets for pull-request tests, and bounded job timeouts. Coverage is diagnostic; prioritize meaningful invariants over a blanket percentage.

## 14. Planned setup and operation commands

These commands are the intended interface, to be implemented and verified in the milestones, not commands that work in the current empty repository.

```bash
cp .env.example .env
uv sync --locked
docker compose up -d db
uv run alembic upgrade head
uv run python -m decisionflow.cli init-checkpoints
uv run python -m decisionflow.cli prepare-embeddings
uv run uvicorn decisionflow.api.app:create_app --factory --host 0.0.0.0 --port 8000
uv run python -m decisionflow.worker
uv run pytest -m 'not live and not embeddings'
uv run pytest -m embeddings
uv run ruff check .
uv run ruff format --check .
uv run mypy src/decisionflow
uv run python -m decisionflow.cli smoke-gemini
```

Run API/worker in separate terminals or use `docker compose up --build api worker` after initialization. The worker launches the MCP subprocess with run scope. The documented stdio integration test performs discovery and tool calls. Compose services use `db` as the internal database hostname; host-terminal instructions use a separate localhost URL only where the database port is explicitly and privately mapped. Avoid ambiguous connection instructions.

The live smoke command requires an explicit live flag/config and announces its small call budget. Mock demos work without a Gemini key. Document volumes, shutdown, migration workflow and backup/restore; destructive volume deletion is an explicit operator action.

## 15. ADRs and tradeoffs to record

1. Modular monolith with API/worker processes and PostgreSQL jobs instead of a separate queue service.
2. Logical graph agents with deterministic tool work and one shared Gemini model.
3. Stable free-tier Flash configuration with strict budgets and no paid fallback.
4. Curated/user-source research rather than mandatory paid general search.
5. Local ONNX embeddings, 384-dimensional pgvector, exact search first.
6. Separate checkpoint history, approved long-term memory and evidence provenance.
7. Official MCP SDK stdio first; shared business services avoid duplicate logic.
8. Explicit revision-bound human approval and local-only draft tickets.
9. Trusted-operator scope with authentication/private networking, public multi-user deployment deferred.

Important limits: free tiers offer no production SLA; evidence verification cannot guarantee truth; autonomous research is only as broad as configured sources; CPU embedding downloads need initial network/disk; checkpoint persistence does not make every external call exactly once; single-worker throughput is deliberately limited. These are documented design tradeoffs, not hidden completion gaps.

## 16. Completion mapping

| User acceptance criterion | Proof |
| --- | --- |
| Submit research via FastAPI | Phase 2 run endpoint/demo/API tests |
| Multi-step LangGraph | Typed graph routing and recorded transitions |
| Tools and MCP retrieval | Phase 4 real stdio discovery/execution within workflow |
| pgvector documents | Phase 3 ingestion/retrieval evaluation |
| Cross-session conversation/project memory | Checkpoint restart and approved-memory tests |
| Referenced decision report | Validated report JSON/Markdown and evidence tests |
| Human approval/resume | Persisted interrupt and revision-bound review tests |
| Safe rate/tool failures | Mock 429/timeout/quota-pause/recovery tests |
| No-quota automated tests | Mock-only default CI and network-block fixture |
| Codespaces reproducibility | Clean-environment demo and resource measurements |

## 17. Sources and validation notes

Primary documentation consulted on 2026-11-11:

- [Google model catalog](https://aistudio.google.com/docs/models) and [Gemini 3.6 Flash capabilities/stable ID](https://aistudio.google.com/docs/models/gemini-3.6-flash).
- [Gemini Developer API pricing](https://aistudio.google.com/docs/pricing#gemini-3.6-flash): free-tier availability, optional paid tools and data-handling distinction.
- [Gemini rate limits](https://aistudio.google.com/docs/rate-limits): project-level RPM/TPM/RPD and account-specific active limits.
- [LangChain Gemini integration](https://docs.langchain.com/oss/python/integrations/chat/google_generative_ai): Developer API configuration, tools, structured output and usage metadata.
- [LangGraph persistence](https://docs.langchain.com/oss/python/langgraph/persistence) and [interrupt reference](https://reference.langchain.com/python/langgraph/types/interrupt): durable state and review resume model.
- [Official MCP Python SDK](https://py.sdk.modelcontextprotocol.io/): stable v2, client/server and supported transports.
- [MiniLM model card](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2): embedding dimensions and input truncation constraints.
- [PyPI package metadata](https://pypi.org/): exact candidate package releases read through each package's public JSON endpoint. Complete compatibility remains an implementation gate.

The user approved this architecture, initial scope, and milestone sequence, with uv required for package management. Implement Phase 1 first and report its validation results. Use mock mode for development and tests; real Gemini smoke tests require explicit user authorization before consuming quota.

### Secret access boundary

Do not paste real keys into chat or commit them. Codespaces secrets keep credentials out of source control but become environment variables accessible to processes in the Codespace, including agent-run shell commands. They do not guarantee secrecy from an agent with execution access. For strict isolation, keep the key in a separate runtime environment inaccessible to the coding agent and run reviewed live smoke tests there yourself. Develop and test this workspace in mock mode without a real key. Never print environment dumps, secret values, or full settings; redact secrets from diagnostics.

## Delivery progress

Phase 1 is split into separately reviewable commits: (1) package/configuration/tests,
(2) Docker/PostgreSQL/Codespaces, (3) API/auth/health/logging, (4) persistence/queue,
(5) mock/Gemini adapter and quota controls. Stop after each stage for user review
and a user-created commit; do not automatically advance or commit.

Stage 1 completed: uv-managed Python 3.12 src package, uv.lock, validated settings,
mock-by-default secret handling, environment template, Ruff/mypy/pytest setup,
and developer instructions. Runtime and dev packages were installed with uv add.
Validated: 15 offline configuration tests, Ruff lint/format, strict mypy, uv pip
check, and wheel/source distribution build. No real API keys or Gemini calls.
At that point, remaining Phase 1 work started at Stage 2. The full Phase 1
acceptance gate remains incomplete until the later foundation stages pass.

Stage 2 completed (2026-11-12), with setup revised on 2026-11-14:
digest-pinned Python 3.12/uv runtime images, a non-root runtime target,
PostgreSQL 17 + pgvector 0.8.7 Compose service with health check/resource
limits/persistent volume, and an opt-in localhost port override. Added database
initialization SQL, build-context secret exclusions, and startup/verification/
persistence instructions. No Python dependencies added. Python development
commands run in the host terminal; Compose manages the database.

Original validation covered Docker builds, Compose configurations, locked
dependency installation, non-root runtime/package import/mock mode, actual
pgvector queries, and a temporary data record surviving database restart.
Removed only that smoke-test table afterward. All 15 tests, Ruff lint/format,
strict mypy and uv pip check passed. No PostgreSQL ports were published.
Database idle memory was approximately 18 MiB; this is not a full-workflow peak
measurement. Test containers were stopped after verification; the named database
volume is preserved. These results predate the setup revision.

Stage 2 clarification: initialize the vector extension on a fresh development
volume now so setup can be exercised independently; Stage 4 Alembic migrations
will ensure it also exists on the application migration path. The runtime image now starts the Stage 3 API. Database-backed application
readiness and persistence remain Stage 4 work.

Container setup references: [uv Docker guide](https://docs.astral.sh/uv/guides/integration/docker/),
[pgvector upstream](https://github.com/pgvector/pgvector).


Stage 3 completed (2026-11-14): FastAPI application factory with injectable
settings, required masked operator token at API startup, constant-time Bearer
authentication for every route except exact `/health`, protected OpenAPI/docs,
and request IDs on responses. Readiness returns 503 until Stage 4 implements
actual database/schema checks. Added structured JSON request logs limited to
safe metadata, generic internal error responses, and a Uvicorn runtime command
with separate access logs disabled. Updated local startup/token documentation.
Locked FastAPI 0.162.7, Uvicorn 0.54.0, and development-only HTTPX 0.28.1 with uv.

Validated: 27 offline tests (15 configuration and 12 API tests), Ruff lint/format,
strict mypy, uv pip check, wheel/source build, and final runtime Docker build.
A non-root container smoke test with a synthetic token and external networking
disabled verified actual HTTP liveness, authentication, readiness, OpenAPI, and
docs responses. No database or Gemini calls were required. Next stage is
persistence/queue after user review and a user-created commit.


Stage 4 completed (2026-11-15): async SQLAlchemy/Psycopg connection lifecycle
with bounded pools/timeouts and masked database configuration. Alembic revision
`0001_foundation` creates projects, threads, runs, jobs, run events, LLM attempts,
and quota windows, plus the vector extension and separate checkpoint schema.
Composite foreign keys enforce project/thread/run consistency; a partial unique
index prevents multiple active runs per thread. Usage tables are the storage
foundation; reservation/rate-limit behavior remains Stage 5 work.

Added authenticated project/thread creation with validated payloads and safe
404/422/503 responses. API startup validates readiness while keeping liveness
available on dependency failure; readiness checks database access, application
revision, vector extension, and the installed checkpoint migration version.
Worker startup refuses an uninitialized schema. Neither process runs migrations.

Added project-scoped job deduplication, short SKIP LOCKED claim transactions,
heartbeats, expiring leases with fresh claim tokens, delayed bounded retries,
and exhausted-job handling that preserves terminal run statuses. Worker shutdown
cancels active work and lets the lease expire. Diagnostic jobs exercise persistence
and the worker without model calls; research/ingestion handlers remain later work.
Future handlers must fence and make business effects idempotent in addition to
queue completion. Job claims and attempt completion have structured operational
logs without payloads or credentials.

Explicit CLI operations initialize LangGraph checkpoint tables and provision a
restricted `decisionflow_app` runtime role using an administrator connection.
Checkpoint setup uses the installed SDK's setup routine with autocommit/dict rows
and a dedicated connection scoped to the checkpoint schema. Runtime DML works
without table creation or migration-version writes. Runtime images include
Alembic configuration and migrations. Documented host/Compose database URLs,
initialization, worker use, test isolation, and private backup/restore; backup
files are excluded from Git and Docker contexts. No editor container setup added.

Resolved SQLAlchemy 2.1.8 with its required asyncio extra, Alembic 1.20.1,
Psycopg 3.3.9, and langgraph-checkpoint-postgres 3.2.1 in uv.lock.
Validated: 33 offline unit tests and 18 real PostgreSQL/pgvector integration tests,
Ruff lint/format, strict mypy, uv pip check, wheel/source builds, and the runtime
Docker image. Integration checks cover migration/model agreement, clean upgrade
and downgrade/re-upgrade, scoped constraints, concurrent claims, deduplication,
lease renewal/fencing, cancellation and killed-process recovery, checkpoint
readback, runtime permissions, API lifespan, and actual worker/CLI subprocesses.
The non-root runtime smoke verified packaged migrations, real HTTP readiness/auth,
project/thread persistence, and diagnostic worker completion with the restricted
role. Tests used only a separate disposable database and synthetic credentials;
no Gemini calls or application database changes were required. Next stage is the
mock/Gemini adapter and quota controls after user review and a user-created commit.


Stage 5 implemented (2026-11-16): added deterministic mock and LangChain Gemini
adapters for schema-validated summaries and an allowlisted diagnostic tool call
with a linked local tool response. Revalidated gemini-3.6-flash availability,
structured output/function calling, and Standard free-tier text pricing against
official Google documentation. The allowlist remains explicit; this does not
verify an arbitrary key's billing state. Locked langchain-google-genai 4.5.0 and
google-genai 3.3.0. The installed LangChain adapter can omit the SDK's explicit
backend flag, so ambient Vertex/enterprise overrides fail closed. Requests use
the fixed Developer API endpoint and explicit supplied key, with ambient tracing
disabled. Set SDK total attempts to one and disable automatic continuation and
automatic function execution so app reservations cover every dispatch.

Alembic revision 0002_model_gate adds persisted diagnostic progress, idempotency,
active-time accounting, bounded resume/step-attempt counters, safe errors/usage,
and a provider concurrency/cooldown slot. The original call/token configuration
is snapshotted without secrets. Before each dispatch, a short transaction checks
the current job lease, run deadline/caps, per-step attempt cap, shared rolling
60-second Gemini request/input-token limits, and provider slot, then commits the
reservation. Every reservation remains counted across crashes, worker retries,
and resumes. Missing provider usage remains unknown; reported usage, including
cache/thinking details where supplied, is separate from conservative estimates.
Reported overruns stop additional dispatch. Input estimation is not a tokenizer
or billing guarantee. Uncertain requests retain a timeout/lease margin before
another local dispatch; remote cancellation/exactly-once inference is not promised.

The worker now processes model diagnostic runs with bounded timeouts and
exponential backoff/jitter/provider retry hints. Daily quota errors pause
immediately; unknown 429s retry within caps then pause. Explicit pauses stop the
active clock and release job processing; unplanned downtime is conservatively
charged. Provider-busy/local-limit pauses expose their wait time. Submission and
resume are idempotent; resume is capped at two and preserves original budgets.
Resume atomically retires old claims before creating a replacement job, so an old
worker cannot overwrite a resumed run. Successful steps survive recovery.

Added authenticated POST /api/v1/runs, scoped GET /api/v1/runs/{id}, and explicit
POST /api/v1/runs/{id}/resume. These expose diagnostic status/results/events/usage,
not a research report or human approval flow. A completed diagnostic uses the
new succeeded status. Added diagnostic-run CLI and separately gated smoke-gemini
--live command: fixed synthetic inputs, at most two physical attempts, 512 output
tokens per call, and no automatic retries. API Gemini submission additionally
requires allow_live=true. Normal imports, health, tests, and CI make no model calls.

Added GitHub Actions with immutable action revisions, a digest-pinned disposable
PostgreSQL/pgvector service, locked installation, dependency/lint/format/type/unit/
integration checks, package builds, and a runtime image build. No provider secrets
are needed. Updated local initialization, diagnostics, quota resume, safety-limit,
and optional live-smoke documentation. No editor container configuration added.

Validation: 50 offline unit tests and 38 real PostgreSQL integration tests pass,
including actual LangChain/Google SDK calls through an in-memory HTTP transport,
SDK retry/continuation request counts, malformed outputs/tools, missing usage,
provider 429/5xx metadata, concurrency, budgets, timeouts/cancellation, idempotent
submission/resume, stale claims, and recovery without repeating a successful step.
Ruff, strict mypy, uv pip check, distribution builds, and runtime Docker checks
pass. The runtime smoke uses mock mode and the restricted database role to verify
API submission -> worker -> persisted result, usage, events, and idempotent replay.
GitHub-hosted CI has not been executed in this session. The live Gemini smoke was
not run: real model/key access remains an explicit user-side validation gate, so
full Phase 1 live acceptance is not yet claimed. Stop for user review/commit;
Phase 2 research orchestration remains separate work.

Stage 5 primary references: [Gemini model](https://aistudio.google.com/docs/models/gemini-3.6-flash),
[Standard pricing](https://aistudio.google.com/docs/pricing#gemini-3.6-flash),
and [LangChain Gemini reference](https://reference.langchain.com/python/langchain-google-genai/chat_models/ChatGoogleGenerativeAI).


## Phase 2 delivery stages

Continue with separately reviewable increments and user-created commits:
1. Research/report contracts, deterministic reference validation, and bounded typed state.
2. Executable LangGraph nodes, mock research-role adapters, branch joins, and bounded routing.
3. Safe research fetching/discovery, persisted source snapshots/evidence, and caching.
4. Research worker/checkpoint integration, scoped submission/status/report endpoints, and recovery.
5. End-to-end complete/partial/contradictory/insufficient-evidence evaluation and documentation.

Phase 2 Stage 1 completed (2026-11-17): added bounded Pydantic contracts for
research plans and allowlisted tool requests, source/evidence references,
analysis, verification, recommendations/abstention, proposed tickets, and usage.
Identifiers and citations must resolve consistently; every report claim has an
explicit assessment. Citation presence alone never marks a fact supported.
Unsupported/contradicted/uncertain critical facts require insufficient-evidence
coverage and abstention. Proposed ticket references reject dangling dependencies
and cycles; these are proposals only, with no ticket persistence or external action.

Evidence excerpts preserve original whitespace. Explicit snapshot validation
checks exact excerpt occurrence in supplied stored text; this does not prove
semantic support or locator accuracy. Source fetching, DNS/redirect checks, and
domain allowlisting remain Stage 3 responsibilities; URL shape validation does
not authorize network access.

Added typed, schema/prompt-versioned workflow state, canonical execution-scope
validation, separate branch evidence/error channels, and a deterministic evidence
reducer. Evidence is deduplicated and sorted by stable ID, rejects conflicting
content rather than overwriting it, and is capped at 64 items per channel. State
validation produces JSON-safe checkpoints capped at 200,000 serialized bytes and
can enforce the original project/thread/run scope. Credentials, clients, ORM
entities, and arbitrary extra state fields are not supported payload fields.

Validation: 43 new offline contract/state tests, plus the 50 existing offline
unit tests; Ruff lint/format, strict mypy, and distribution builds. Database
integration tests are unchanged and remain opt-in; no database or Gemini calls
were needed for this isolated domain/state increment. No dependency changes.
Executable graph nodes, actual checkpoint execution, and research/report API
wiring remain the next stages. Stop here for user review and commit.


Phase 2 Stage 2 completed (2026-11-18): locked LangGraph 1.2.22 and added an
executable graph with separate planner, analysis, verification, and synthesis
mock roles. External evidence and the knowledge placeholder run in parallel;
a list-form join waits for both. Known source failures preserve sibling evidence;
unexpected infrastructure failures propagate for checkpoint recovery. Typed state
now includes immutable execution limits, deadline/counters, source references,
branch metadata, pending requests, coverage, and a mock usage snapshot.

Routing permits bounded targeted research and at most one schema repair per role
node. Normal fixtures use four mock role calls; useful research repair uses six.
Role/tool/round/deadline/timeout/cancellation limits are independent of the graph's
recursion limit. Insufficient remaining repair budget routes to synthesis without
additional research; unresolved critical facts require abstention. Report
validation checks exact stored excerpts and forbids replacing verified artifacts,
coverage, provenance, timestamps, or usage during synthesis.

Compilation requires an explicit checkpointer. Execution keys include project,
conversation thread, and run IDs. Scope/question/prompt/limit changes are rejected
on resume, and a fresh invocation cannot overwrite existing checkpoints. Added
an offline InMemorySaver demo and a real PostgreSQL checkpointer integration test
that reopens connections, rebuilds the graph, and resumes failed work without
repeating the completed parallel branch or planner. Report-ready graphs end with
awaiting_review; actual review interrupts/approval remain Phase 4.

This stage is mock-only: no network fetching, Gemini research calls, report API,
or worker wiring. Mock counters cover checkpointed node updates; a failed node
can replay and these counters are not the durable provider-attempt ledger.
Production graph calls must be wired through the existing PostgreSQL budget gate
and worker lease checks in Stage 4. Real source persistence/fetch policy is Stage 3.
Added an offline scenario CLI and workflow architecture/reading documentation.

Validated 162 tests: 93 existing offline unit tests, 30 graph tests, and 39 real
PostgreSQL integration tests. Covered complete/partial/repair/contradictory/
insufficient fixtures, schema repair, independent bounds, branch scheduling,
timeouts/cancellation, report tampering, scope isolation, and memory/PostgreSQL
checkpoint recovery. Ruff, strict mypy, locked dependency checks, distribution
builds, and a network-disabled non-root container demo were also verified.
Tests used synthetic credentials and a disposable database; no live model calls.
Stop for user review and commit before Stage 3 safe research implementation.

Phase 2 Stage 3 completed (2026-11-19): added a centralized allowlisted HTTPS
fetch service with all-address public-IP validation, literal-IP dialing, original
Host/TLS certificate hostname, manual bounded redirects, fresh credential-free
clients, disabled ambient proxy use, and total download deadlines. UTF-8 HTML,
plain text and Markdown extraction is byte/character bounded. Compressed responses
are refused before decompression; PDF extraction remains the ingestion phase.

Added bounded operator-curated URL discovery and Wikipedia public API title search,
followed by article fetching; search snippets are not evidence. Expected fetch
failures become structured errors while successful sibling sources are retained.
LangChain-compatible tool schemas and a bounded dispatcher validate the full call
batch before effects and link results to tool call IDs, without an autonomous loop.

Migration 0003 adds project-scoped source versions and evidence with composite
foreign keys, replay uniqueness and update-protection triggers. Source snapshots
retain canonical/final URLs, titles, timestamps and extracted-text SHA-256 hashes.
A project/URL TTL cache reuses recent snapshots across runs; refreshes append new
versions, including unchanged hashes. A run pins its first snapshot/evidence per
URL across recovery. Advisory locks serialize concurrent fetches. Evidence records
exact leading excerpts and character locators; initial relevance is zero, not a
semantic assessment. Snapshot reads require attachment to the authorized run.

PersistedResearchTools implements the graph boundary and validates existing
project/thread/run scope. The demo remains offline and mock-based. Research worker,
provider-gate integration and scoped report API routes remain Stage 4; local
document retrieval remains Phase 3. Updated configuration examples, README and
research tool documentation without changing the README badge presentation.

Validated 205 tests: 160 offline tests and 45 real PostgreSQL integration tests.
Coverage includes SSRF/address mixtures, redirects/rebinding, body/type/time limits,
real HTTPX TCP/TLS hostname behavior, bounded LangChain dispatch, immutable snapshots,
cache refresh/replay, concurrency, cross-project denial and graph-to-storage execution.
Ruff, strict mypy, dependency compatibility, distribution builds and runtime Docker
builds passed. Tests used fake external HTTP/DNS, synthetic credentials and a
separate disposable database; no live research or Gemini requests were made.
Stop for user review and commit before Stage 4 worker/API integration.

Phase 2 Stage 4 completed (2026-11-20): wired research execution into the durable
worker while retaining diagnostic workflow compatibility. Submission snapshots
workflow identity, graph limits and research policy without secrets. Added scoped,
operator-authenticated research submission/status/report/resume routes under
/api/v1/research/runs. Idempotency detects cross-workflow reuse; pending reports
return 409 and unknown/wrong-project research runs return 404. Validated briefs
are persisted in existing run results and finish at awaiting_review; actual review
interrupts, approvals and external writes remain Phase 4. No migration is required.

Research execution uses PostgreSQL checkpoints with lease-token fencing on both
checkpoint and pending-write commits. Worker/tool/model/finalization paths check
ownership. Durable role response caching preserves completed provider work across
a crash before checkpoint advancement; a completed final checkpoint can finalize
the run without repeating synthesis. Infrastructure failures retain pending graph
work for the queue's bounded retry, while shutdown allows lease expiry/reclaim.
Ambiguous physical dispatches stay counted; remote exactly-once delivery is not
claimed. A virtual graph clock preserves the durable active allowance across
explicit quota pauses, without resetting the original budget on resume.

Added distinct planner/analysis/verification/synthesis Gemini prompts and
single-physical-request structured adapters, with untrusted context in user data,
disabled tracing/hidden retries/continuation/function execution, and one bounded
schema/JSON repair. The existing PostgreSQL gate wraps every physical role attempt,
reserving for the full context, role instructions and response schema. Rejected
responses retain reported usage and can exhaust the original budgets. Server code
fills report usage from the durable ledger after synthesis; unavailable provider
counts remain unknown. Retryable provider failures pause for deliberate bounded
resume instead of sleeping inside a node. The conservative default input budget
may stop larger/retried reports; new-run budget increases remain operator choices.

Mock worker runs persist clearly synthetic source snapshots/evidence through the
real storage service and never construct HTTP/Gemini clients. Live execution
requires explicit consent and the existing verified model configuration. Current
host restrictions intersect the frozen allowlist and current resource limits may
tighten fetch limits, so recovery cannot broaden network permissions. Added API,
worker/recovery and reading-order documentation; preserved README badge styling.

Validated 224 tests: 168 offline tests and 56 real PostgreSQL integration tests.
New coverage includes research API auth/scope/idempotency, persisted mock sources,
server-owned usage, schema repairs, quotas/resume, original budgets/deadlines,
provider configuration changes, stale checkpoint claims, rejected-response usage,
recovery with a new connection pool/replacement claim, and final-checkpoint recovery.
The real Gemini SDK was exercised only against an in-memory HTTP transport for
all four roles, quota classification, malformed JSON and single-request behavior.
Ruff, formatting, strict mypy, dependency compatibility, distribution builds and
non-root/network-disabled Docker API/worker smoke checks passed. No real-key model
or external research requests were made. The temporary test database was separate
from application data.
Stop for user review and commit before Stage 5 end-to-end evaluations/documentation.

Phase 2 Stage 5 completed (2026-11-21): added a deterministic, explicitly synthetic
acceptance runner for complete, partial, contradictory, insufficient-evidence and
bounded targeted-repair outcomes. Independent labels check coverage, decision,
assessment, evidence counts, role/tool/round limits, synthetic scope and partial
limitations; report contracts and exact source-excerpt occurrence are validated.
The evaluator exits nonzero on failure and runs without settings, credentials,
a database or networking. CI now runs the command as an explicit acceptance step.

Added five reproducible JSON sample briefs with fixed synthetic timestamps/IDs,
plus tests comparing checked-in examples against freshly generated output. Offline
role counts are four normally and six for targeted repair; the standalone fixtures
reserve no physical provider attempts and keep unavailable token counts unknown.
These labels measure orchestration/provenance acceptance, not model semantic quality.

Added end-to-end PostgreSQL acceptance cases using real authenticated project/run
submission, worker dispatch and leases, safe source fetching/HTML extraction with
fake DNS/HTTP, source/evidence persistence and hashes, checkpoints, durable model
reservations, ordered events and scoped report reads. Only role outputs and external
network responses are simulated. Every outcome passes through the report API;
wrong-project access is denied, repeated reads are stable, completed checkpoints
have no pending work, and source excerpts/locators match stored versions. Tests
use an explicit 100000-token conservative input cap for the six-call fixture;
production defaults and budget enforcement are unchanged.

Two negative end-to-end cases verify that fabricated excerpts and recommendations
on contradicted critical premises are withheld from the report API. They finish
failed, retain attempt accounting and publish no report. The unsupported decision
uses at most one synthesis schema repair. Existing quota/crash/stale-claim, SSRF,
provenance and untrusted-prompt tests remain part of the full suite.

Validated 234 tests: 171 offline tests and 63 real PostgreSQL integration tests.
Ruff, formatting, strict mypy, dependency compatibility, distribution builds and
the runtime image build passed. The evaluation command was also checked in a
non-root, network-disabled, read-only container. Test credentials were synthetic;
no live external research or Gemini requests were made. Updated README status,
acceptance commands/results, sample links and limitations while preserving badges.

Phase 2 is complete against the synthetic acceptance criteria. A real-key Gemini
smoke and real semantic-quality evaluation remain unperformed. Knowledge ingestion,
embeddings/retrieval and memory remain Phase 3; MCP, actual human-review interrupts
and approved writes remain Phase 4; broader operational hardening remains Phase 5.
Stop for user review and commit before planning/implementing Phase 3.

## Phase 3 delivery stages

Continue in separately reviewable increments; defer unused schema until its service exists:
1. Durable document upload/staging metadata, ingestion jobs and scoped status endpoints.
2. Bounded Markdown/TXT/PDF extraction, normalized snapshots/locators and versioning.
3. Tokenizer-aware chunks, pinned cached local embeddings and pgvector persistence.
4. Project-filtered knowledge retrieval and evidence/citation integration into research.
5. Approved-memory foundations, context budgeting and versioned conversation summaries.
6. Multi-turn/retrieval recovery, labeled evaluation fixtures and phase documentation.

Phase 3 Stage 1 implemented (2026-11-22): added migration 0004 for scoped document
metadata and document-linked ingestion jobs. Composite foreign keys prevent
cross-project references, and job constraints prevent mixing document and run work.
Chunk/vector/memory/source-document schema is deferred to the stages that implement
it rather than introducing unexercised placeholder tables.

Added authenticated raw-body upload and scoped document/job status endpoints.
Streaming enforces a configurable 10 MiB maximum and total upload timeout, including
requests without Content-Length. Filename/extension/type checks reject path-like
names and unsupported types; files use generated UUID paths with private file modes.
Text must be valid UTF-8 without NUL/binary signatures. PDF staging checks the header
only; structural validity, page counts, encryption and extraction limits are Stage 2.
Files are flushed/fsynced and renamed before metadata/job commit; ambiguous commit
failures preserve possibly referenced files, with orphan retention documented.
Matching idempotency replays reuse metadata/jobs; changed requests return conflict.

The worker validates staged-file size/hash/signature under document-specific lease
fencing and marks documents staged or failed. Recovery reuses completed validation;
stale claims cannot finalize documents, and exhausted jobs mark queued documents
failed. Symlinks/nonregular files are rejected. No extraction, embedding model,
knowledge retrieval, model inference or remote network requests are performed.
Status explicitly reports searchable=false. Added shared upload storage configuration,
a non-root writable runtime directory, Compose volume reservation and usage docs.

Stage 1 validation: 263 tests passed (190 offline, 73 PostgreSQL integration),
including migration drift/downgrade/re-upgrade, upload/worker/status flow,
concurrent idempotency, scope constraints, changed/missing/symlinked files,
stale claims, exhausted retries, interrupted/timed-out streams and size limits
without Content-Length. The final private-file creation refinement passed all ten
document integration tests. Ruff, formatting, strict mypy, distribution builds,
runtime image build and a non-root/network-disabled staging/API smoke passed.
No live model, embedding download or external research calls were made.
Phase 3 Stage 1 is complete; stop for user review and commit before Stage 2 extraction.

Phase 3 Stage 2 implemented (2026-11-23): added isolated Markdown/TXT/PDF
extraction and immutable normalized-text snapshots. Migration 0005 adds
project-scoped snapshots, text hashes, extractor version metadata, page/heading
segments and explicit document revision chains. Revisions receive new UUIDs and
incremented versions; scoped predecessor references and one-successor uniqueness
prevent cross-project versions and branching over an already superseded version.
Idempotency includes the requested predecessor; historical snapshots remain readable
and update-protected. Source/report retrieval integration remains Stage 4.

New upload jobs now transition to extracted or failed. Existing Stage 1 staged
files can be queued through the idempotent document /extract endpoint. The scoped
/text endpoint returns validated normalized text and exact end-exclusive Unicode
character spans, with 1-based PDF page numbers or Markdown ATX heading labels.
Unknown/wrong-project documents return 404 and unavailable text returns 409.
Extracted documents remain searchable=false: chunks/embeddings/retrieval are
future stages. No partial snapshot is stored after an extraction failure.

Added the locked official pypdf dependency. Parsing runs in a fresh Linux child
with configured CPU, address-space, wall-time, page-count and character limits,
plus bounded IPC output, section counts, file descriptors and disabled core dumps.
The child receives no ambient credentials, blocks socket/process creation through
a Python audit guard, and opens only a regular no-follow staged input. It hashes
the exact bytes parsed against stored metadata, rejecting changes after upload.
Cancellation/timeout kills and reaps the child, including cancellation during
subprocess-handle delivery. This is a resource boundary, not an OS security sandbox.

UTF-8 text is normalized to Unicode NFC/LF with trimmed trailing whitespace;
Markdown sections and PDF pages are joined by blank lines. Markup remains untrusted
literal data. Encrypted/malformed/empty PDFs, any page without extractable text,
oversized outputs and exceeded limits fail with controlled categories. No OCR,
rendering, JavaScript, external links or model inference is used. Complex PDF
reading order/tables remain best-effort. Snapshot commits are lease-fenced and
idempotent across recovery; an obsolete worker cannot publish after lease loss.
Updated upload/extraction/versioning/limit documentation and configuration examples.

Stage 2 validation: 298 tests passed (213 offline and 85 PostgreSQL integration).
Coverage includes real PDF/text/Markdown extraction, encrypted/malformed/empty/
textless/page-limited inputs, normalized heading/page offsets, section and text
limits, bounded parser output, abnormal child exit, timeout/cancellation/startup
cleanup, secret-free child environment, hash verification, migration drift and
rollback/re-upgrade, version/idempotency/scope constraints, immutable snapshots,
legacy staged-file queueing, scoped text API access and snapshot recovery/fencing.
Ruff, formatting, strict mypy, dependency compatibility, distribution/image builds
and a real PDF extraction smoke in a non-root/read-only/network-disabled runtime
passed. Synthetic fixtures and a separate disposable database were used; no live
model, embedding download or external research calls were made.
Phase 3 Stage 2 is complete. Stop for user review and commit before Stage 3
chunking, cached local embeddings and pgvector persistence.

Phase 3 Stage 3 implemented (2026-11-24): added model-token-aware document chunks,
local CPU embeddings and project-scoped pgvector index persistence. The chunker
uses the verified MiniLM WordPiece tokenizer, default 200 content-token windows and
30-token overlap inside page/heading boundaries. Re-tokenizing each exact substring
prevents slicing from causing hidden truncation. Chunks retain immutable snapshot
character offsets and page/heading locators; excess counts/fragment sizes fail clearly.

Pinned FastEmbed's supported sentence-transformers/all-MiniLM-L6-v2 ONNX export
from Qdrant/all-MiniLM-L6-v2-onnx at revision
d13954661f83248295ba75c1ed411eef3b7b936e, with committed SHA-256 checksums for all
six model/tokenizer files. The explicit prepare-embeddings CLI downloads/verifies
the public artifacts into ignored persistent storage without credentials or user
text. Runtime only reads local verified files, with no fallback downloads. One CPU
model loads lazily per worker with one default/two maximum ONNX threads, bounded
batches, disabled tokenizer parallelism/ONNX telemetry, and no model API calls.
All vectors are finite, nonzero, 384-dimensional and explicitly L2-normalized.

Migration 0006 adds versioned document indexes, immutable exact chunks and an
immutable project/text-hash/model-fingerprint vector cache. Scoped composite foreign
keys prevent cross-project, wrong-document and mixed-model references; database
checks enforce vector norms/dimensions. Fingerprints include artifact checksums,
revision, FastEmbed/ONNX/tokenizer versions and normalization identity. Changed
model/chunk profiles create new indexes rather than rewriting prior data. The
worker rejects a queued profile from a different model runtime installation.
Cache insertion order is deterministic to reduce concurrent lock conflicts.

Added authenticated index submission/status and paginated chunk reads. Requests
are idempotent for each snapshot/model/chunk profile; failed indexes permit at
most two explicit retries with original limits. Separate indexing jobs have leases,
crash retries and exhaustion handling. All chunks/new cache vectors commit atomically
after ownership checks; failed or obsolete attempts publish no partial index.
Identical text reuses vectors within a project, including across document versions;
projects never share vector-cache entries. Extraction remains intact on index failure.
Current native inference may finish its bounded batch after task cancellation;
model calls are serialized and stale work cannot commit. No OS worker-memory
sandbox is claimed. Search/research retrieval remains Stage 4, and API responses
still distinguish index ready from searchable=false.

Added model-cache volume/directory setup, explicit dependency locks and README/env
instructions. Weights are absent from Git and image builds. Normal CI uses synthetic
vectors and skips real-model tests unless an existing --embedding-cache is supplied.
Opt-in tests verify the actual tokenizer/provider, deterministic unit vectors and
real model vectors persisted through pgvector, without any network/model downloads.

Stage 3 validation: 321 tests passed with the explicit local model/database options
(226 non-database tests and 95 PostgreSQL tests, including both opt-in real-model
checks). Coverage includes token overlap/offsets/Unicode boundaries, missing/corrupt
cache policy, pinned public setup downloads, finite/dimension/norm rejection,
transactional vectors/chunks and cosine SQL, within-project cache reuse, scope and
mixed-model foreign keys, failure rollback, timeout, stale claims during inference,
post-commit recovery and bounded retries. The real ONNX model produced deterministic
384-dimensional unit vectors on CPU and round-tripped through pgvector. Ordinary
CI remains network-free and skips real-model tests unless a cache is supplied.
Ruff, formatting, strict mypy, dependency compatibility, distribution/image builds,
and non-root/read-only/network-disabled inference from the verified cache passed.
Only the explicit setup downloaded public model artifacts; no document text was
sent externally and no Gemini/model API requests were made. The model cache remains
local and ignored; the disposable PostgreSQL database is separate from app data.
Phase 3 Stage 3 is complete. Stop for user review and commit before Stage 4 retrieval.

Phase 3 Stage 4 implemented (2026-11-25): added authenticated, project-scoped
knowledge search and document-backed research citations. Queries use the verified
local CPU embedder and exact pgvector cosine ranking over ready indexes with the
matching model fingerprint. The newest document version is the default; a newer
unindexed revision suppresses the old version, while explicit document filters
permit historical retrieval. Latest compatible indexes, score thresholds, bounded
candidate/result counts, adjacent/repeated chunk suppression and a total timeout
keep retrieval bounded. Empty collections do not require loading model weights.
Scores express similarity, not verified semantic support or probabilities.

Migration 0007 adds immutable knowledge collection records and document-backed
source/evidence references with scoped composite foreign keys. Sources reference
immutable document snapshots instead of duplicating full text. Evidence retains
exact character ranges, optional PDF page/heading locators, chunk identity and
bounded excerpts. Multiple chunks can cite one source. A run/request replay returns
its original collection, including empty results, even after new versions arrive;
concurrent collection requests reuse source/evidence rows. Worker claims fence
publication, and stored chunk/snapshot provenance is validated before persistence.
Downgrade refuses to discard document citations silently.

Research runs freeze retrieval settings/model identity and reuse the worker's
local embedder. The mock workflow can synthesize reports containing document
references while clearly labeling its semantic assessments as synthetic. Existing
URL collection and fixture-only behavior remain covered. Document/index status
now exposes compatible search readiness, including default-version eligibility.
README, environment settings and research documentation describe API usage,
limits, replay behavior and the external excerpt boundary for future live runs.

Stage 4 validation: 335 tests passed with the explicit local model/database options
(229 non-database and 106 PostgreSQL tests). Coverage includes real local ranking
on a small labeled corpus, project/version isolation, thresholds/deduplication,
empty/missing-cache behavior, immutable and concurrent replay, document-backed
reports, large snapshots, exact PDF locators and downgrade protection. Ruff,
formatting, strict mypy, dependency compatibility, wheel/sdist and container builds
passed. A non-root, read-only, network-disabled container exposed the new API schema
and produced a normalized 384-dimensional CPU query embedding from the existing
read-only cache. No live Gemini or external research calls were made. This small
ranking check does not establish broad semantic retrieval quality.
Phase 3 Stage 4 is complete. Stop for user review and commit before Stage 5
approved-memory foundations, context budgets and versioned summaries.

Phase 3 Stage 5 implemented (2026-11-26): added approved-memory foundations,
immutable conversation turns and versioned summaries, and local prompt budgeting.
Migration 0008 stores bounded memory candidates with scoped report/supersession
provenance and separate immutable operator decisions. Pending/rejected candidates
are excluded from selection; direct operator preferences cannot claim scraped
report provenance. Other memory kinds require a research report and cannot become
active until that report is approved. Interactive report approval remains Phase 4.
Supersession preserves history and takes effect only after explicit approval;
project-row serialization makes competing approvals deterministic. Candidate UUIDs
and identical decisions replay safely. The actor is an operator-supplied audit
label, not a separately verified user identity.

Memory selection considers at most 64 active candidates, prioritizes preferences,
lexically ranks matching historical research, and selects up to eight entries with
approval/report references and an explicit not-freshly-verified marker. Research
submission freezes this selection, the latest summary and four complete previous
turns using its existing transaction, avoiding nested connection-pool acquisition.
These untrusted continuity inputs do not create evidence or change workflow scope.
The existing draft report/checkpoint boundary remains separate from memory approval.

Report completion atomically appends a question/executive-summary turn linked to
the canonical report; replays do not duplicate or overwrite it. Composite foreign
keys prevent cross-project and wrong-thread run references. Six completed turns
trigger a new immutable, deterministic extractive summary covering all but the
latest four. Summary assembly considers at most 20 older turns, preserves whole
quoted pairs and run IDs within 2,000 ASCII-serialized bytes, and records omissions.
Long turns may be omitted entirely. This deliberately lossy convenience does not
guarantee retention of every constraint, uncertainty or evidence detail; raw turns,
canonical reports and separately approved preferences remain authoritative. Scoped,
bounded API reads expose candidates/decisions, raw turns and summary versions.
No summarization model requests or automatic memory promotion were added.

Prompt assembly preserves required policy/request/research evidence and admits
approved memories, summary and whole recent turns within the remaining allowance.
Defaults are a 12,000 estimated-token input target and a 32,000-token context window,
reserving configured output space and 1,024 thinking tokens. The ASCII JSON bytes/2
heuristic is explicitly an estimate, not a guaranteed token bound or a live-provider
calibration; the pre-existing stricter byte-based quota reservation and actual usage
settlement remain intact. Context events record estimates without prompt contents.
Required context overflow stops before dispatch with context_budget_exhausted.
Policies and snapshots are frozen per run; later approvals do not affect retries.
README/env/research documentation describe operation, limits and deferred review work.

Stage 5 validation: all 347 tests passed on a freshly migrated disposable PostgreSQL
database, including the existing cached real-model checks (232 non-database and
115 integration tests). New coverage exercises approval/rejection restrictions,
concurrent supersession, immutable history, project/thread isolation, frozen context,
whole-turn budgeting, output/thinking reservations, Unicode summary omissions,
versioned compression, replay-safe report recording and data-bearing downgrade
protection. Clean downgrade/re-upgrade, Ruff, formatting, strict mypy, dependency
compatibility, synthetic workflow evaluation, wheel/sdist and runtime image builds
passed. A non-root, read-only, network-disabled container validated the memory/
continuity API schema and local context assembly. The disposable PostgreSQL
container was removed after validation. No live Gemini or external research calls
were made; no model downloads were required. Summaries and token sizing remain
local and deterministic.
Phase 3 Stage 5 is complete. Stop for user review and commit before Stage 6
multi-turn/retrieval recovery, labeled evaluation fixtures and phase documentation.

Phase 3 completed (2026-11-27): finished the remaining recovery/evaluation work as
one milestone rather than adding further delivery subdivisions. Added a labeled
three-document/three-query English retrieval corpus, exercised through real cached
MiniLM inference, extraction/indexing and pgvector. Top-1 accuracy and recall@3 both
passed at 3/3, with threshold checks. This tiny engineering/gardening corpus measures
ranking only and does not establish broad semantic quality or factual support.

Added a combined follow-up/restart acceptance check: complete a document-backed
report, record its turn, simulate rejection in the harness, and submit the next
question on the same thread. Crash after durable knowledge collection, index a new
document revision and supersede the approved preference, then reclaim the expired
lease through a fresh database client. Recovery preserves the original collection,
old exact document citations and frozen memory/history; it does not duplicate the
planner reservation or conversation turn. Report resolution is simulated explicitly
because the interactive approval/rejection workflow remains Phase 4 work.

Fixed continuity snapshots to retain the actual prior report status at submission,
so a rejected historical draft is not mislabeled as merely unreviewed. Updated the
README and knowledge validation documentation with the completed phase boundary,
reproducible checks and explicit evaluation limits. No dependencies or migration
were added. Next development should focus on the usable human review/approved-action
workflow in Phase 4, without introducing additional Phase 3 stages.

Final Phase 3 validation: all 348 tests passed with the disposable PostgreSQL and
verified local model-cache options (232 non-database and 116 integration tests).
Ruff, formatting, strict mypy and whitespace checks passed. No live Gemini,
external research requests or model downloads were made. Changes remain available
for review/commit; this completes Phase 3 rather than starting another substage.

## Phase 4 delivery progress

The first increment adds operator approval and rejection. Production research
runs checkpoint a LangGraph interrupt after validating and persisting the report.
They release the worker while awaiting review. The API returns the report
revision and accepts one revision-bound decision and optional feedback. It
commits the immutable review, queue job and audit event together. Exact
idempotency replays return the accepted decision, while stale revisions and
competing decisions return 409.

The review job matches the checkpoint report against the persisted brief and
resumes the same graph. It can recover after the graph saves its decision and
before the worker updates the run status. Earlier Phase 3 drafts with completed
validation checkpoints can also be reviewed. Resolution uses no model calls.
Approved reports can serve as provenance for separately approved memory candidates.

The remaining Phase 4 work includes report revision requests, MCP stdio routing,
and approved local ticket creation.

Validation: 348 tests passed against disposable PostgreSQL with pgvector. Three
cached-model tests were skipped because no verified embedding cache was supplied.
The review tests cover both decisions, API authorization and scope, stale
revisions, concurrent idempotency, and worker recovery for interrupted and legacy
checkpoints. Ruff, formatting, strict mypy and whitespace checks passed.

The second increment adds report revision requests with required operator feedback.
The worker resumes the same checkpoint at synthesis using the existing verified
artifacts and remaining run budget. Revised synthesis responses have their own
durable cache and usage identity. The new draft returns to `awaiting_review`.
Quota resume and recovery after checkpoint writes continue the accepted revision.

Migration `0010_report_revisions` backfills existing briefs as revision 1 and
keeps an immutable row for each published draft. Reviews are bound to a single
revision and the API exposes earlier drafts and ordered review history. Memory
candidates bind to the published revision at proposal, and follow-up continuity
uses the latest published summary from each prior run. The new-run default
estimated input allowance rises from 40,000 to 60,000 to cover the standard mock
report and one revision. Existing runs retain their frozen allowance.

The remaining Phase 4 work is MCP stdio routing and approved local ticket creation.

Validation: 352 tests passed with disposable PostgreSQL and pgvector. Three
tests requiring a verified embedding cache were skipped. Coverage includes
stale approval and review replay, revision publication after worker loss,
quota resume, original budget exhaustion, memory provenance, migration
backfill, and preservation of existing reviews. Ruff, formatting, strict mypy
and whitespace checks passed.


The third increment delivers local MCP stdio with the official SDK v2.3. The
worker launches the installed interpreter in isolated mode, initializes and
discovers the server, validates both schemas, and maps the allowlisted tool
into LangChain. The three tools provide scoped knowledge search, paginated
approved decisions, and bounded document excerpts. The production graph
retrieves knowledge over MCP and retains the existing fenced provenance checks
and replay-stable evidence collection. The child uses the configured local
embedding cache and database connection. Startup, calls, output, and teardown
are bounded, with typed research outcomes for transport and tool failures.

Approved local ticket creation remains the final Phase 4 increment.

Validation: the full suite passed with 365 tests on disposable PostgreSQL and
the verified MiniLM cache. Real stdio coverage includes discovery and all three
read tools, project isolation, approved-decision provenance, and a document
citation produced by the production worker. The focused MCP suite also passed
after adding two cases for child exit and malformed protocol frames (10 tests).
Ruff, formatting, strict mypy, lock validation, package compatibility, and
wheel/source builds passed.

Phase 4 completed (2026-12-01): connected the final approved-action flow without
adding further delivery stages. The fourth MCP tool, create_draft_ticket, delegates
to a shared transactional service. The operator API explicitly selects one proposal
from the exact approved report revision and calls the real stdio client. The server
checks its bound project/run scope and locks the run while verifying current report
approval and equality with the immutable proposal before committing a local draft.
Pending/rejected reports, stale revisions and altered proposals cannot create tickets.
Research graph roles continue to issue reads only; report approval creates no actions
automatically. External issue publication remains disabled.

Migration 0011 adds immutable local tickets and per-project operation records with
exact report/review foreign keys. Ticket IDs are deterministic per report revision
and proposal. Project-scoped operation keys replay the same result, conflicting keys
fail, and different keys for one proposal still share one draft. The draft, operation
record and audit event commit together; a lost MCP response can be retried safely.
Downgrade refuses to discard saved tickets. Authenticated reads expose saved drafts.
Proposal dependency IDs remain references into the brief, not automatically executed
or materialized actions.

Verified the existing separate memory candidate/approval boundary using a real
revised-and-approved report: only the selected candidate becomes active and retains
revision provenance. Added a clearly synthetic mock proposal and regenerated the
three recommendation sample reports, making the local action flow usable without
a Gemini key. README and workflow documentation describe the complete review,
revision, local ticket and selected-memory flow and its replay/approval limits.

The new integration checks exercise real MCP writes, pre-approval and rejection
denial, exact-payload enforcement, stale revisions, concurrent keys, conflicting
keys, lost-response API recovery, scope isolation, selected memory promotion and
data-bearing downgrade protection. The built non-root/read-only/network-disabled
container exposes the action API and discovers all four MCP tools over real stdio.
Distribution and runtime builds, locked dependency compatibility, Ruff, formatting,
strict mypy and synthetic report evaluation passed. No live Gemini calls, external
research requests or embedding downloads were made.

Final validation: all 372 tests passed against disposable PostgreSQL with the
verified local embedding cache, including real MCP subprocess discovery/execution,
review/revision restart recovery and the five approved-action integration checks.
The first full run lost the six-second opt-in test lease during cold embedding
startup while the image build competed for CPU; the isolated check and the full
sequential rerun passed (372/372). This did not require weakening lease checks or
changing inference behavior. The disposable database is separate from application
data and was removed after validation. Changes remain uncommitted for review.
Phase 4 is complete; only Phase 5 reliability/operational polish remains.

Phase 5 completed (2026-12-02) as one final milestone. Reviewed the existing recovery,
cancellation, heartbeat, quota, malformed-MCP, approval and isolation coverage rather
than introducing extra delivery stages. Added a read-only sanitized doctor command
for database/checkpoint/vector readiness, upload writability and verified local
cache status. It exposes no connection strings or exception details and makes no
model/download requests. Two new tests cover healthy/unready diagnostics and secret
exclusion. CI now audits locked dependencies with the installed uv OSV audit command;
the point-in-time audit found no known vulnerabilities/adverse statuses in 107
packages. Existing lint/type/test/build checks remain quota-free.

Added scripts/demo.py to drive the actual authenticated API and worker through a
new project, optional document extraction/indexing, cited report, exact approval,
selected ticket, selected memory promotion and a context-aware follow-up. It never
sends live authorization and retains its own demo data for inspection. The script
asserts a document citation when documents are requested. Updated README status,
added a deployment/recovery/backup runbook and concise architecture decisions, and
ignored local backup output. No migrations, runtime dependencies, external action
adapters or paid deployment were added.

Final acceptance: all 374 tests passed with disposable PostgreSQL and the verified
local model cache, including real MCP stdio. Ruff, formatting and strict mypy passed;
the runtime image built from locked dependencies. The complete document-backed
mock demo passed in API/worker/database containers with read-only application roots,
shared uploads and read-only weights, totaling two CPU quotas. It used eight
synthetic role attempts, one local ticket and one explicitly selected active memory;
the later run retained both memory and previous-turn context. No Gemini requests or
model downloads were made. A fresh custom-format database restore preserved report,
ticket, memory/evidence and checkpoint counts (31 checkpoints), and upload hashes
matched after restoring the coordinated upload snapshot. Doctor passed on both
original and restored stacks. The validation database/volumes are disposable and
separate from application data.

Sixty container samples observed individual API/worker/database memory maxima of
195.3/535.4/225.2 MiB respectively (955.9 MiB summed maxima), including MCP children.
This was a small mock workload with resource quotas on a shared host; sampled
measurements may miss brief peaks and do not establish general production capacity.
The operations guide records these limits and the restore procedure. Live-key
Gemini verification remains explicitly opt-in/unperformed; public multi-user hosting,
external writes and broad semantic-quality guarantees remain outside the accepted
scope. The five planned implementation phases are complete, pending user review
and commit of the final milestone.
