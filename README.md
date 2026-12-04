# DecisionFlow

![Python](https://img.shields.io/badge/Python-3.12-3776AB?style=flat-square&logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?style=flat-square&logo=fastapi&logoColor=white)
![Streamlit](https://img.shields.io/badge/Streamlit-FF4B4B?style=flat-square&logo=streamlit&logoColor=white)
![Uvicorn](https://img.shields.io/badge/Uvicorn-4051B5?style=flat-square&logo=python&logoColor=white)
![Pydantic](https://img.shields.io/badge/Pydantic-E92063?style=flat-square&logo=pydantic&logoColor=white)
![pydantic-settings](https://img.shields.io/badge/pydantic_settings-E92063?style=flat-square&logo=pydantic&logoColor=white)
![Gemini](https://img.shields.io/badge/Gemini-8E75B2?style=flat-square&logo=googlegemini&logoColor=white)
![LangChain](https://img.shields.io/badge/LangChain-1C3C3C?style=flat-square&logo=langchain&logoColor=white)
![LangGraph](https://img.shields.io/badge/LangGraph-1C3C3C?style=flat-square&logo=langgraph&logoColor=white)
![MCP](https://img.shields.io/badge/MCP-000000?style=flat-square&logo=modelcontextprotocol&logoColor=white)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-17-4169E1?style=flat-square&logo=postgresql&logoColor=white)
![pgvector](https://img.shields.io/badge/pgvector-4169E1?style=flat-square&logo=postgresql&logoColor=white)
![SQLAlchemy](https://img.shields.io/badge/SQLAlchemy-D71F00?style=flat-square&logo=sqlalchemy&logoColor=white)
![Alembic](https://img.shields.io/badge/Alembic-6BA81E?style=flat-square)
![Psycopg](https://img.shields.io/badge/Psycopg-3-336791?style=flat-square&logo=postgresql&logoColor=white)
![FastEmbed](https://img.shields.io/badge/FastEmbed-DC244C?style=flat-square)
![ONNX Runtime](https://img.shields.io/badge/ONNX_Runtime-005CED?style=flat-square&logo=onnx&logoColor=white)
![MiniLM](https://img.shields.io/badge/all--MiniLM--L6--v2-FFD21E?style=flat-square&logo=huggingface&logoColor=black)
![pypdf](https://img.shields.io/badge/pypdf-006699?style=flat-square)
![python-multipart](https://img.shields.io/badge/python_multipart-3776AB?style=flat-square)
![Beautiful Soup](https://img.shields.io/badge/Beautiful_Soup_4-59666C?style=flat-square)
![HTTPX](https://img.shields.io/badge/HTTPX-2B5B84?style=flat-square)
![jsonschema](https://img.shields.io/badge/jsonschema-000000?style=flat-square&logo=json&logoColor=white)
![uv](https://img.shields.io/badge/uv-DE5FE9?style=flat-square&logo=uv&logoColor=white)
![uv_build](https://img.shields.io/badge/uv__build-DE5FE9?style=flat-square&logo=uv&logoColor=white)
![pytest](https://img.shields.io/badge/pytest-0A9EDC?style=flat-square&logo=pytest&logoColor=white)
![pytest-asyncio](https://img.shields.io/badge/pytest_asyncio-0A9EDC?style=flat-square&logo=pytest&logoColor=white)
![Ruff](https://img.shields.io/badge/Ruff-D7FF64?style=flat-square&logo=ruff&logoColor=261230)
![mypy](https://img.shields.io/badge/mypy-2A6DB2?style=flat-square&logo=python&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-2496ED?style=flat-square&logo=docker&logoColor=white)
![Docker Compose](https://img.shields.io/badge/Docker_Compose-2496ED?style=flat-square&logo=docker&logoColor=white)
![GitHub Actions](https://img.shields.io/badge/GitHub_Actions-2088FF?style=flat-square&logo=githubactions&logoColor=white)
![GitHub Codespaces](https://img.shields.io/badge/GitHub_Codespaces-181717?style=flat-square&logo=github&logoColor=white)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue?style=flat-square)](LICENSE)

Multi-agent research and decision support with evidence-linked reports, bounded
Gemini workflows, and human review.

**Status:** Planned implementation complete (Phases 1–5). Research, local document
retrieval, durable review/revision, explicit ticket and memory actions, and
context-aware follow-ups are implemented. Final acceptance includes the complete
mock container flow, backup/restore, dependency audit and resource measurements.
See the [operations runbook](docs/operations.md) for startup and the executable demo,
and [architecture decisions](docs/architecture-decisions.md) for scope and tradeoffs.
Live Gemini access has not been tested against a real key. See the
[implementation plan](IMPLEMENTATION_PLAN.md) for the approved architecture.

The badges cover the full planned stack. The LangGraph workflow currently uses
mock fixtures; document extraction and local indexes are available through the
API. The research worker retrieves project knowledge through local MCP stdio.
Operator-approved memory and report review are available. GitHub Codespaces is
optional. Exact installed versions are in [uv.lock](uv.lock).

## Architecture

![DecisionFlow architecture: Streamlit, FastAPI, durable LangGraph worker, optional Gemini, scoped MCP tools, local document embeddings, PostgreSQL/pgvector and the human review loop.](docs/images/architecture.svg)

The API queues durable work; the worker gathers evidence and produces a report.
Review pauses execution for the operator. Ticket creation and memory promotion
require explicit selection and approval. Gemini calls are opt-in; embeddings and
MCP stdio run locally. [Open the full-size diagram](docs/images/architecture.svg).

## Start locally

With uv and Docker installed, run this from the repository:

```bash
./start.sh
```

The launcher syncs locked dependencies, creates `.env` with a generated operator
token if missing, starts the local PostgreSQL service, applies migrations and
initializes checkpoints/runtime grants, then runs the browser UI, API and worker together.
It preserves existing configuration. Open **http://127.0.0.1:8501** and enter the operator token saved in `.env`.
The API stays at `http://127.0.0.1:8000`; `/health` checks its liveness.
Ctrl+C stops all three application processes and leaves the database/data intact.
Use `./start.sh --port 8001 --ui-port 8502` to choose different ports. To stop PostgreSQL too,
run `docker compose -f compose.yaml -f compose.local.yaml stop db`.

This launcher targets the local Compose database and expects the runtime
`DATABASE_URL` to use `decisionflow_app` with the matching
`DATABASE_RUNTIME_PASSWORD`. Custom administrator credentials can be supplied with
`MIGRATION_DATABASE_URL`; existing database passwords are not reset automatically.
The default mode is mock. Model weights are not downloaded on startup; if needed,
prepare them once with `uv run python -m decisionflow.cli prepare-embeddings`.
Advanced manual startup and the complete demo are in the
[operations runbook](docs/operations.md).

## Mock research workflow

Run the executable graph without a database, API key, or network access:

```bash
uv run --locked python -m decisionflow.workflow.demo --scenario complete
uv run --locked python -m decisionflow.workflow.demo --scenario repair
```

Available fixtures: `complete`, `partial`, `repair`, `contradictory`, and
`insufficient`. Output contains a validated JSON decision brief plus mock role/tool
counters. Normal execution uses four mock role calls; the repair fixture uses six.
The data and assessments are synthetic, and provider usage remains zero/unknown.

The graph runs planner → parallel external/knowledge branches → evidence join →
analysis → verification → bounded repair or synthesis → report validation.
`awaiting_review` means the report is ready. Human review interrupts are enabled in
the database-backed worker. The standalone demo uses fixture tools and stops after validation.

See [workflow details](docs/research-workflow.md) for the graph, limits, checkpoint
recovery, and how this differs from the existing durable model diagnostic.

## Document uploads and extraction

Apply `uv run --locked alembic upgrade head` with the migration administrator,
then refresh runtime grants with the existing `init-runtime-role` command.
Run the API and worker with the same persistent `UPLOAD_DIRECTORY` (default
`uploads` relative to their working directory; prefer an absolute path in deployment).

Upload raw file bytes with an explicit filename and matching content type:

```bash
curl -X POST "http://127.0.0.1:8000/api/v1/projects/${PROJECT_ID}/documents?filename=notes.md" \
  -H "Authorization: Bearer ${OPERATOR_API_TOKEN}" \
  -H 'Idempotency-Key: notes-upload-1' \
  -H 'Content-Type: text/markdown' \
  --data-binary @notes.md
```

The API returns 202 and a document UUID. Read its status at
`/api/v1/projects/{project_id}/documents/{document_id}`. The worker checks the
stored bytes and runs extraction in a resource-limited subprocess. Documents
transition `queued` → `extracted` or `failed`, with a safe error category.
Indexing remains a separate explicit operation below. A compatible ready index
makes `searchable` true for document-filtered retrieval; `default_searchable` also
requires that no newer document revision exists.
Supported inputs are UTF-8 `.txt`/`.md` and `.pdf`, up to 10 MiB. PDF validation
happens asynchronously: encrypted, malformed, oversized, or textless PDFs fail clearly.

Read the immutable normalized text and citation spans at
`GET /api/v1/projects/{project_id}/documents/{document_id}/text` with the same
Authorization header. Pending/failed text returns 409; unknown/wrong-project IDs
return 404. PDF pages are numbered from one; character offsets are zero-based,
end-exclusive offsets into the returned normalized text. Markdown ATX headings
are retained as section labels; markup remains untrusted text, never rendered.

New uploads extract automatically. To process a file left `staged` by Stage 1,
POST `/api/v1/projects/{project_id}/documents/{document_id}/extract`. This operation
is idempotent and does not reparse an already extracted document. Failed documents
return 409; upload a new revision after correcting input or extraction limits. Apply the latest
migration and refresh runtime grants before starting the updated API/worker.

To upload a new revision, add `previous_document_id={document_id}` to the upload
query and supply a fresh idempotency key. The prior version must belong to the
same project and have the same filename/type. A revision gets a new UUID and an
incremented version; only one successor per version is allowed. Old snapshots
remain readable and cannot be overwritten. Reusing an idempotency key with a
different revision parent returns 409. Uploading without a parent starts a new
independent document at version 1, even when its filename matches another upload.

Extraction defaults: 200 PDF pages, 1,000,000 text characters, 1,000 text segments,
20 seconds wall time, 10 seconds CPU, and 512 MiB child address space. Page, text,
time and memory limits are configurable within the bounds in `.env.example`.
The Linux parser child receives no ambient credentials, disables network/process
creation through a Python audit guard, and is killed/reaped on cancellation or timeout.
These are parser resource boundaries, not an OS security sandbox. It performs no
OCR, JavaScript execution, image rendering, link following, or model inference.
Any PDF page without extractable text is rejected, including an otherwise legitimate
blank page. Complex PDF reading order/tables may extract imperfectly; inspect text
before relying on it. See the [pypdf extraction guide](https://pypdf.readthedocs.io/en/stable/user/extract-text.html).

Text is normalized to Unicode NFC and LF newlines, trailing whitespace is removed,
and page/section text is joined with blank lines. Locators apply to this snapshot,
not the raw uploaded bytes or PDF coordinates. Extraction records its algorithm/
pypdf version and SHA-256 of normalized text. Snapshots are stored in PostgreSQL,
separately from the raw upload hash. A failed new revision never modifies an older
snapshot. PDF/resource failures store no partial extracted snapshot.

This endpoint streams the raw body, not multipart form data. Original filenames
are metadata only; stored files use generated UUID names. Raw files are retained for
explicit maintenance/recovery, outside Git and the Docker build context. Keep backups
of both PostgreSQL metadata and the upload directory together. In Docker, mount
the same volume at `/app/uploads` in both API and worker containers; Compose
reserves `decisionflow_document-uploads` for this purpose. The runtime image
initializes `/app/uploads` for its non-root user. Do not expose this directory via
a static file server. Upload limits and timeouts are configured in `.env.example`.

A matching idempotency key/content/filename/type returns the existing document;
a changed request returns 409. Wrong-project status reads return 404. Raw files
are not served by these endpoints. An interrupted stream removes its partial file.
A process/database failure after the final rename can leave an unreferenced upload;
retain it until explicit maintenance verifies no document refers to its UUID.
The application never deletes potentially committed files after an uncertain commit.

## Local embedding indexes

Apply the latest migration and refresh runtime grants. Download the public model
once into the persistent cache; this explicit setup command needs network access
but no model API key or database connection:

```bash
uv run --locked python -m decisionflow.cli prepare-embeddings
```

The command downloads about 91 MB of pinned ONNX/tokenizer artifacts from
[`Qdrant/all-MiniLM-L6-v2-onnx`](https://huggingface.co/Qdrant/all-MiniLM-L6-v2-onnx),
FastEmbed's supported export of `sentence-transformers/all-MiniLM-L6-v2`.
The revision is fixed to `d13954661f83248295ba75c1ed411eef3b7b936e`, and every
required file is verified against a committed SHA-256 checksum. Model weights
stay outside Git and the runtime image. Worker execution never downloads them.
A missing/corrupt cache produces a controlled failed index, leaving extraction intact.

The setup command and worker must share `EMBEDDING_CACHE_DIRECTORY` (default
`.model-cache`, relative to their working directory). In Docker, mount the same
persistent volume at `/app/.model-cache`; Compose reserves
`decisionflow_embedding-models`, and the image initializes a directory owned by
its non-root user. After setup, the cache can be mounted read-only in the worker.
The API queues work without loading the model. One CPU model is loaded lazily per
worker, with one ONNX thread by default (maximum two), tokenizer parallelism and
ONNX telemetry disabled, and batches of eight texts (maximum sixteen).

Queue an index for an extracted document:

```bash
curl -X POST "http://127.0.0.1:8000/api/v1/projects/${PROJECT_ID}/documents/${DOCUMENT_ID}/indexes" \
  -H "Authorization: Bearer ${OPERATOR_API_TOKEN}"
```

The 202 response includes an index UUID. Poll
`GET /api/v1/projects/{project_id}/documents/{document_id}/indexes/{index_id}`
with the same Authorization header. Status is `queued`, `ready`, or `failed`,
with a safe error category. Responses include model/revision/fingerprint,
chunking parameters, and paginated chunks (`offset=0&limit=50`, maximum 100).
Chunk text retains exact normalized-snapshot offsets and page/heading labels.
Embeddings themselves are not exposed by this endpoint.

Index requests are idempotent for a snapshot/model/chunking profile. A failed index
can be retried by the same POST at most twice after fixing its cause. Retries
preserve the original work limits; use a new document revision to change those limits. Queue-level
crash retries remain separately bounded. A successful index is never rebuilt in
place; changed model fingerprints or chunking profiles create a new index.
Fingerprints include artifact checksums, model revision, runtime/tokenizer versions
and the normalization algorithm. A worker rejects a queued profile whose model
fingerprint no longer matches its installation. This prevents mixing vector spaces.

Chunks use the verified WordPiece tokenizer, defaulting to 200 content tokens with
30-token overlap within each page/section. Content windows are re-tokenized after
slicing and cannot exceed 220 tokens plus model special tokens, below the 256-token
model limit. Small boundary chunks may be shorter; no overlap crosses a page/section.
The worker refuses excess chunks (default 2,000; maximum 5,000), oversized fragments,
invalid/zero/nonfinite vectors and timeouts. Normalized 384-dimensional vectors are
stored once per project/text-hash/model fingerprint in pgvector, with immutable
chunk references. Identical text can reuse vectors within its project, across
versions; projects never share vector-cache entries. Chunks and new cache entries
commit atomically after lease checks, so failed batches publish no partial index.

Indexing runs locally with no Gemini calls. Its wall-time deadline defaults to
120 seconds. Native inference is not run in the PDF sandbox: cancellation stops
further batches/DB writes, while an already executing thread may finish its bounded
batch. Calls on the shared model are serialized. These defaults bound work and
memory growth but are not an OS hard memory limit for the worker.

`ready` means vectors are stored. A compatible selected index is now searchable
through the project knowledge endpoint below. The model is primarily English;
Unicode offset checks do not establish multilingual retrieval quality. No retrieval
accuracy claim is made by these storage tests.

Normal CI uses synthetic vectors and never downloads weights. To exercise an already
prepared real model, opt in explicitly (use an absolute cache path):

```bash
uv run --locked pytest tests/unit/test_local_embeddings.py \
  --embedding-cache /absolute/path/to/.model-cache
uv run --locked pytest tests --embedding-cache /absolute/path/to/.model-cache \
  --integration-db-url 'postgresql://decisionflow:synthetic-index-password@127.0.0.1:55432/decisionflow_test'
```

The database command requires an existing disposable loopback `_test` database;
its fixtures clear test data. Tests use CPU-only inference and local files.
See [FastEmbed's model API](https://github.com/qdrant/fastembed/blob/main/fastembed/text/text_embedding.py)
and [pgvector's SQLAlchemy integration](https://github.com/pgvector/pgvector-python#sqlalchemy).

## Project knowledge retrieval

Apply migration 0007 and refresh runtime grants. With extracted/indexed documents
and the verified local model cache, search a project using:

```bash
curl -X POST "http://127.0.0.1:8000/api/v1/projects/${PROJECT_ID}/knowledge/search" \
  -H "Authorization: Bearer ${OPERATOR_API_TOKEN}" \
  -H 'Content-Type: application/json' \
  -d '{"query":"How do workers renew leases?"}'
```

Responses contain exact chunk text, document/version/snapshot/index/chunk IDs,
page/heading and character offsets, and cosine similarity scores. **Scores rank
retrieval matches; they are not probabilities or verified factual support.**
The default minimum score is 0.30, an initial configurable heuristic rather than
a calibrated quality guarantee. The default result cap is six (`top_k` can request
fewer, up to the operator's configured cap; the absolute maximum is twelve).
SQL filters project, ready index and current model fingerprint before ranking.

By default, only current revision tips are considered. An uploaded but unindexed
or failed revision suppresses its predecessor, avoiding silent use of outdated
facts. To intentionally search a historical version, include its UUID in
`document_ids` (maximum sixteen, all must belong to the project or the request
returns 404). Filenames are not document identities. For each document, the most
recently completed ready compatible index is selected. Adjacent/overlapping hits
and repeated text within one document are suppressed from a bounded candidate pool
(default 128, maximum 256), so fewer than `top_k` results may be returned.

Empty projects return no hits without loading the model. Missing/corrupt model
files return 503 when query embeddings are needed. Queries are limited to 1,000
characters and the model's 256-token input cap; overlong queries are rejected, not
silently truncated. Retrieval has a default 15-second deadline and no automatic
network/model downloads. Set `KNOWLEDGE_*` limits in `.env.example` deliberately.

The research worker now implements `retrieve_knowledge` using the same service.
Model roles supply a query; the execution scope supplies the project. Graph tools
cap each request at four hits to stay within the overall 32-source budget.
Document sources reference immutable extraction snapshots; evidence stores exact
excerpts (up to 1,200 characters) and locators. Multiple chunks can cite one
source, and final reports verify excerpts against the scoped stored snapshot.
Source references use version-specific `document_id` values instead of URLs.

Each successful knowledge request—including an empty result—is persisted by
run/request ID. Recovery reuses its original evidence, scores and source identities
even if new indexes or document versions appear. A targeted follow-up needs a new
request ID to retrieve afresh. Reusing an ID with a different query is rejected.
The first citation of a repeated source/locator retains its original evidence
identity and score. Retrieval settings/model identity are snapshotted per run.

Mock role execution can now consume real project text through local embeddings;
its semantic assessments remain explicitly synthetic. Standalone demo/evaluation
fixtures remain unchanged and fully synthetic. Local retrieval sends no text to an
external service. If you explicitly enable a live Gemini research run, selected
project excerpts become part of that run's model context, alongside other evidence.
No live Gemini calls are made by tests. A small labeled English corpus checks local
ranking as a smoke test, not a broad retrieval-quality benchmark.

See [research tool provenance](docs/research-tools.md#document-knowledge-and-provenance)
for persistence, replay and migration details.

## Phase 2 acceptance evaluation

Run the labeled synthetic matrix without a database, API key, or network:

```bash
uv run --locked python -m decisionflow.workflow.evaluation
```

It checks complete, partial, contradictory, insufficient-evidence, and targeted-repair
outcomes. Ordinary cases use four mock role calls; targeted repair uses six. Sample
[complete](docs/examples/reports/complete.json) and
[abstaining](docs/examples/reports/contradictory.json) briefs are checked in and
reproducible. These are workflow acceptance fixtures, not measured Gemini accuracy.

The opted-in database suite additionally covers API submission → worker → safe
fetching with fake HTTP → source/evidence storage → checkpoints → report reads,
plus rejection of fabricated excerpts and unsupported recommendations.
See [evaluation details](docs/research-workflow.md#phase-2-acceptance-evaluation)
for commands, expected outcomes, and remaining limitations.

## Research tools

The graph can receive `PersistedResearchTools.from_settings(database, scope, settings)`
for a server-selected project/thread/run. It supports allowlisted HTTPS URLs,
operator-curated documentation URLs, and Wikipedia discovery followed by article
fetching. Apply the new schema with `uv run alembic upgrade head` before using it.
The research API and worker use this boundary; live calls still require explicit
operator opt-in. No real-key Gemini test has been performed.

Configure exact hosts and curated URLs in `.env` using JSON arrays; the default
allowlist contains only `en.wikipedia.org`. Sources outside it return policy errors.
HTML and UTF-8 text are supported; compressed responses and PDFs are rejected.
See [research tool details](docs/research-tools.md) for policy, cache semantics,
limitations, and a suggested code reading order.

## Durable research API

After database initialization, start the API and worker with the same runtime
configuration. Mock mode needs no Gemini key and persists a clearly synthetic brief.

```bash
uv run --locked python -m decisionflow.worker
```

Submit with your project UUID and a fresh idempotency key:

```bash
curl -X POST http://127.0.0.1:8000/api/v1/research/runs \
  -H "Authorization: Bearer ${OPERATOR_API_TOKEN}" \
  -H 'Idempotency-Key: research-example-1' \
  -H 'Content-Type: application/json' \
  -d '{"project_id":"<project UUID>","question":"Compare the synthetic options"}'
```

Use the returned run UUID to read `/api/v1/research/runs/{run_id}?project_id={project_id}`
and `/api/v1/research/runs/{run_id}/report?project_id={project_id}` with the same
Authorization header. The latest published report includes the `Report-Revision`
header. Add `&revision=1` to load an earlier draft. A run with no published
report returns 409. Unknown revisions and wrong-project runs return 404.
The existing `/api/v1/runs` endpoints remain diagnostic-compatible.

Apply `uv run --locked alembic upgrade head` to install migration
`0010_report_revisions` before running the updated API and worker. Then submit
an operator decision while the run is `awaiting_review`:

```bash
curl -X POST "$API_URL/api/v1/research/runs/$RUN_ID/review?project_id=$PROJECT_ID" \
  -H "Authorization: Bearer $OPERATOR_API_TOKEN" \
  -H 'Idempotency-Key: review-example-1' \
  -H 'Content-Type: application/json' \
  -d '{"revision":1,"decision":"approve","feedback":"Reviewed the report"}'
```

Use `approve`, `reject`, or `revise` with the current report revision. A revision
request requires nonblank feedback of up to 1,000 characters. The API returns
202 and queues the decision. Poll for `approved`, `rejected`, or `awaiting_review`
with a higher `report_revision`. The worker uses the existing verified
evidence and remaining run budget to synthesize that draft. If the attempt
fails or pauses, the latest published draft remains available.

Read all accepted reviews at
`/api/v1/research/runs/{run_id}/reviews?project_id={project_id}`. An identical
submission with the same key returns the original review. A stale revision or a
competing decision returns 409. Approval makes that revision eligible as
provenance for a separately approved memory candidate.

The default estimated-input allowance is 60,000 for new runs, up from 40,000,
to fit an initial report and one revision in the standard mock workflow. Existing
runs keep their frozen allowance. Larger reports or provider retries can exhaust
the original allowance before a revision succeeds.

See [durable execution](docs/research-workflow.md#durable-worker-and-api) for recovery,
quota resume, budget accounting, and the distinction between mock and live research.

## Approved local actions

Apply `uv run alembic upgrade head` before starting the API/worker (migration
`0011_local_tickets`). If default runtime grants are not configured, re-run
`init-runtime-role` after migrating.

After an approval review has finished and the run status is `approved`, select a
proposal ID from that exact report revision. Create one local ticket at a time:

```bash
curl -X POST "$API_URL/api/v1/research/runs/$RUN_ID/tickets?project_id=$PROJECT_ID" \
  -H "Authorization: Bearer $OPERATOR_API_TOKEN" \
  -H 'Idempotency-Key: selected-ticket-1' \
  -H 'Content-Type: application/json' \
  -d "{\"revision\":1,\"proposal_id\":\"$PROPOSAL_ID\"}"
```

The API calls `create_draft_ticket` over real MCP stdio. The server rechecks the
current approval, project/run scope, and exact proposal contents in the write
transaction. Pending/rejected reports and superseded revisions are denied.
Report approval alone creates no tickets or memories. The mock workflow includes
one clearly synthetic proposal when it recommends an option, so this flow can be
tried without a live Gemini key.

The result contains the local ticket `id`, original proposal under `ticket`,
`revision`, `review_id`, timestamp and `status: local_draft`. Creation/replay returns
200. Read saved drafts with
`GET /api/v1/research/runs/{run_id}/tickets?project_id={project_id}`. Reads require
the operator token and return at most 100 drafts. Proposal dependency IDs remain
references to proposals in the approved brief; saving a draft does not execute
those dependencies or create other proposals automatically.

Retry a failed/lost response using the same idempotency key. Different keys for
the same proposal still return the same deterministic ticket ID. Reusing a key
for a different ticket returns 409. Approval/payload conflicts also return 409;
transport failures return 503 and can be retried with the original key. Local
tickets and operation records are immutable, with revision/review foreign keys
and a transactional audit event. Downgrade refuses to silently discard saved drafts.

For reusable memory, explicitly propose only the chosen content through
`POST /api/v1/projects/{project_id}/memories` with `kind: decision` (or
`research_summary`/`recommendation`) and `source_run_id`. Then approve that candidate
through `POST /api/v1/projects/{project_id}/memories/{memory_id}/decision`. The
candidate binds to the current report revision and cannot activate from an
unapproved or stale revision. Preferences still come directly from the operator.

These actions save local drafts and project memory. No external issue publication
or external MCP write adapter is configured.

## Local MCP tools

The research worker launches the installed DecisionFlow MCP server over stdio
when it needs project knowledge. No additional service or port is required.
The server provides four project-scoped tools:

| Tool | Result |
| --- | --- |
| `search_knowledge_base` | Up to four ranked chunks with scores and source locators |
| `retrieve_document` | Up to 4,000 characters from a document segment, optionally selected by page or heading |
| `list_project_decisions` | Up to eight approved report decisions per page with their revision and review IDs |
| `create_draft_ticket` | Save an exact proposal from the approved revision as a replay-safe local draft |

The worker supplies the project, run, and database settings to the subprocess.
Tool arguments must match that project scope. The worker validates returned
chunks against stored snapshots before it commits evidence and citations.
MCP failures appear as research tool errors and the report can still use
evidence from other sources.

The [research workflow guide](docs/research-workflow.md#local-mcp-transport)
describes the transport and the real-stdio integration tests.

## Development setup

Install [uv](https://docs.astral.sh/uv/getting-started/installation/), then run:

```bash
uv sync --locked
cp .env.example .env
```

The `.python-version` file selects Python 3.12; uv downloads it if needed.
`uv.lock` records exact dependency versions. Add dependencies with `uv add` (or
`uv add --dev` for development tools) and commit both manifest and lock changes.
Dependencies for later stages will be added as their functionality is implemented.

## Docker Compose database

Run Python development commands in your host terminal. These database commands
require Docker Engine and Compose:

```bash
docker compose up -d --wait db
docker compose exec db sh -c 'psql -X -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "SELECT 1;"'
docker compose stop db
```

The database has a health check, resource caps, and a named `postgres-data` volume.
No database port is published by default. The public example password is only
for this disposable private development environment. Set your own PostgreSQL
credentials in an ignored `.env` file if needed; no Gemini key belongs there.
Changing PostgreSQL initialization variables does not change credentials already
stored in an existing volume; update the database role deliberately instead.

To connect from a host Python process or SQL client, explicitly enable loopback
port publishing:

```bash
docker compose -f compose.yaml -f compose.local.yaml up -d --wait db
```

Then use `127.0.0.1:5432` rather than `db`. Set `POSTGRES_PORT` to choose another
host port. Keep database access private when using a remote workspace.

### Initialization, persistence, and runtime image

The pgvector extension is created by `docker/postgres/001-vector.sql` when a new
database volume is initialized. This script does not rerun on existing volumes.
For an existing development database missing the extension, execute:

```bash
docker compose exec db sh -c 'psql -X -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "CREATE EXTENSION IF NOT EXISTS vector;"'
```

The initial `POSTGRES_USER` is a local development administrator. Use it only
for migrations, initialization, and maintenance. Run the API/worker with the
restricted `decisionflow_app` role.

After starting the database with the localhost override, initialize from the
repository root. The administrator URL below matches the disposable defaults;
adjust it if you changed credentials, database name, or published port:

```bash
export MIGRATION_DATABASE_URL='postgresql://decisionflow:decisionflow-local-only@127.0.0.1:5432/decisionflow'
DATABASE_URL="$MIGRATION_DATABASE_URL" uv run --locked alembic upgrade head
DATABASE_URL="$MIGRATION_DATABASE_URL" uv run --locked python -m decisionflow.cli init-checkpoints
DATABASE_URL="$MIGRATION_DATABASE_URL" uv run --locked python -m decisionflow.cli init-runtime-role
```

`init-runtime-role` reads `DATABASE_RUNTIME_PASSWORD` from `.env` and provisions
`decisionflow_app` with data access in the application and checkpoint schemas,
without schema creation, table creation, or migration-version writes. Use the same
administrator for later migrations and repeat role provisioning afterward to
refresh grants. Checkpoint setup is an explicit operation and is safe to repeat.

The `.env` runtime `DATABASE_URL` must use `decisionflow_app` and its matching
password. Percent-encode reserved characters in URL passwords. These commands
leave no administrator URL override on the API/worker command. Alembic owns the
application schema and vector extension; LangGraph owns the `checkpoints` schema's
tables. Startup checks readiness but never runs migrations.

The API and worker each allow at most three ORM connections by default. An
active research checkpoint saver uses one dedicated connection, for a default combined
budget of seven, below PostgreSQL's configured 30. Connection, query, readiness,
and pool-wait timeouts are bounded.

`docker compose stop` and `docker compose down` preserve the named database volume.
Avoid `docker compose down --volumes`, which destroys its data. Data survives
container rebuilds/restarts but not deletion of the workspace or underlying disk.
Create private backups before maintaining persistent project data:

```bash
mkdir -p .backups
docker compose exec -T db sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc' > .backups/decisionflow.dump
```

`.backups/` is excluded from Git and Docker builds. Copy backups to private durable
storage. To replace a database from a backup, stop API/worker first, deliberately
run the following destructive restore, then repeat runtime-role provisioning:

```bash
docker compose exec -T db sh -c 'pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --clean --if-exists --no-owner --no-acl' < .backups/decisionflow.dump
```

The backup includes application and checkpoint tables, but not PostgreSQL login
passwords or roles. Never use volume deletion as a migration step.

Build and inspect the separate runtime image:

```bash
docker build --target runtime -t decisionflow:local .
docker run --rm --env-file .env --network decisionflow_default \
  -e DATABASE_URL='postgresql://decisionflow_app:decisionflow-app-local-only@db:5432/decisionflow' \
  -p 127.0.0.1:8000:8000 decisionflow:local
docker run --rm decisionflow:local python -c "from decisionflow.config import Settings; print(Settings().llm_mode)"
```

The runtime image installs only locked runtime dependencies, runs as `app`, and
contains no local `.env` files or development caches. Its default command
starts the API on port 8000 and requires `OPERATOR_API_TOKEN`. The container
example assumes the default local runtime credentials; adjust its URL if changed.
Python, uv, and
pgvector images are pinned by digest; refresh those references deliberately when
upgrading, then repeat container checks.

## API startup and health

Generate an operator token locally with `uv run python -c "import secrets;
print(secrets.token_urlsafe(32))"` and put it in the ignored `.env` file as
`OPERATOR_API_TOKEN`. An empty or missing token prevents API startup. Mock mode
needs no Gemini key.

```bash
uv run --locked uvicorn decisionflow.api.app:create_app --factory --host 127.0.0.1 --port 8000 --no-access-log
```

In another terminal, set `OPERATOR_API_TOKEN` to your local token, then run:

```bash
curl -i http://127.0.0.1:8000/health
curl -i -H "Authorization: Bearer ${OPERATOR_API_TOKEN}" http://127.0.0.1:8000/health/ready
curl -H "Authorization: Bearer ${OPERATOR_API_TOKEN}" http://127.0.0.1:8000/openapi.json
```

`/health` returns minimal liveness without authentication. All other routes
require Bearer authentication, including `/docs` and `/openapi.json`. Readiness
returns 200 only when the database, application migration revision, vector
extension, and checkpoint migration version are ready; otherwise it returns 503.
Liveness remains available if the database fails. The worker refuses to start
against an uninitialized schema. Workflow endpoints arrive later. For `/docs`,
use a browser client that can attach the Authorization header; the schema is embedded, and Swagger's Authorize
button sets the token for API calls. Swagger assets load from a public CDN.

Responses include `X-Request-ID`; callers may supply 1–64 letters, digits,
underscores, or hyphens. Other values are replaced with a generated ID. JSON
request logs contain the ID, method, matched route template, status, duration,
and exception class when relevant. Headers, bodies, raw paths, query strings,
and exception messages are excluded. Keep `--no-access-log` to avoid Uvicorn's
separate URL logging. CORS is closed by default.

## Projects, threads, and diagnostic jobs

Create a project, copy its returned UUID, then create a thread:

```bash
curl -H "Authorization: Bearer ${OPERATOR_API_TOKEN}" -H 'Content-Type: application/json' \
  -d '{"name":"Research","description":"Local demo"}' http://127.0.0.1:8000/api/v1/projects
curl -H "Authorization: Bearer ${OPERATOR_API_TOKEN}" -H 'Content-Type: application/json' \
  -d '{"title":"First question"}' http://127.0.0.1:8000/api/v1/projects/PROJECT_UUID/threads
```

Both endpoints return 201. Invalid input returns 422, a missing project returns
404, and database unavailability returns a safe 503. Every project belongs to the
single authenticated operator; this stage does not implement multiple user accounts.
Threads and runs are constrained to the correct project in PostgreSQL.

Enqueue a deterministic diagnostic job and run one worker iteration:

```bash
uv run --locked python -m decisionflow.cli enqueue-diagnostic --project-id PROJECT_UUID --key demo-1
uv run --locked python -m decisionflow.worker --once
```

Repeat enqueueing with the same project/key to obtain the same job ID, including
after completion. Reusing a key for different operation parameters fails. Inspect
the synthetic demo result with the database administrator:

```bash
docker compose exec db sh -c 'psql -X -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "SELECT id, kind, status, attempts FROM jobs ORDER BY created_at DESC LIMIT 10;"'
```

Run `uv run --locked python -m decisionflow.worker` for continuous polling.
Legacy `enqueue-diagnostic` jobs only exercise the queue. Model-backed diagnostics
use `diagnostic-run` or the run API below. The ingestion kind is reserved for a
later handler. Diagnostic completion uses `succeeded`, which does not imply a
human-approved research decision.

Workers claim one job at a time using short `FOR UPDATE SKIP LOCKED` transactions,
renew the lease every third of its duration, and use a fresh token for each claim.
The lease defaults to 30 seconds and attempts default to three. Retries are delayed
and capped. SIGINT/SIGTERM cancels current work and leaves its claim to expire;
a restarted worker reclaims it after expiry. Old tokens cannot renew or finish a
new claim. Exhausted jobs become `failed`. Future handlers must also fence and
make their own business writes idempotent; queue leasing alone cannot guarantee
exactly-once external calls.

## Model-backed diagnostic runs

Apply the new migration with the administrator URL, then repeat runtime-role
provisioning as described above. Keep `LLM_MODE=mock` for the following demo.
Submit a diagnostic using your project UUID:

```bash
curl -H "Authorization: Bearer ${OPERATOR_API_TOKEN}" \
  -H 'Idempotency-Key: mock-demo-1' -H 'Content-Type: application/json' \
  -d '{"project_id":"PROJECT_UUID","question":"Verify the diagnostic adapter"}' \
  http://127.0.0.1:8000/api/v1/runs
uv run --locked python -m decisionflow.worker --once
curl -H "Authorization: Bearer ${OPERATOR_API_TOKEN}" \
  'http://127.0.0.1:8000/api/v1/runs/RUN_UUID?project_id=PROJECT_UUID'
```

Alternatively enqueue with `uv run --locked python -m decisionflow.cli diagnostic-run
--project-id PROJECT_UUID --key mock-demo-1`. Submission returns 202; status reads
return the persisted result, events, attempt reservations, reported usage, and
pause/failure details. Supply `thread_id` to reuse a thread; omit it to create one.
A matching idempotency replay returns the same run, while a changed request or
another active run on the same thread returns 409. Scoped mismatches return 404.
Idempotency keys contain 1–120 letters, digits, underscores, or hyphens.

The diagnostic performs two steps: a schema-validated summary, then a forced
`diagnostic_echo` tool call. Only the exact argument `{"value":"ok"}` is accepted;
the local response carries the original tool-call ID. No research is performed,
and no third model call is needed. Each successful step is persisted so recovery
can continue from the next step. Mock mode returns deterministic synthetic data
and leaves provider usage unknown.

Every dispatch requires a committed PostgreSQL reservation and a current job
lease. Calls, retry counts, token reservations, and effective settings survive
worker restarts. Each physical attempt remains counted, including timeouts or
crashes with an unknown provider outcome. Reported input/output/cache/thinking
usage is stored separately from byte-based input estimates and output allowances.
Reported usage above the budget stops further dispatch. Estimates are not exact
token counts or billing limits.

Defaults allow 12 physical attempts per run, 60,000 estimated input tokens,
30,000 reserved output tokens, 2,500 outputtokens per call, and up to two retries
per step. Retries use exponential backoff plus jitter and provider retry hints.
The 600-second active-work deadline includes retry waits and conservatively counts
unplanned downtime; explicit quota pauses stop the active clock. Job retries and
quota resume never reset the original run budgets.

A durable provider slot allows one in-flight request for each provider-project
label, with rolling 60-second request/input-token checks in Gemini mode. Use the
same `PROVIDER_PROJECT_LABEL` for every process sharing a Google project. An
uncertain dispatch retains its slot until its timeout plus a lease margin expires.
This bounds local dispatch concurrency; it cannot cancel work already accepted by
a remote provider. Other clients using the Google project can still consume quota.

Daily quota exhaustion pauses immediately. Unknown 429s receive bounded retries
then pause. Local rate limits/provider-busy conditions also pause and release the
job lease. Status includes `next_retry_at` when a provider hint or local wait is
known. Resume deliberately after that time:

```bash
curl -X POST -H "Authorization: Bearer ${OPERATOR_API_TOKEN}" \
  -H 'Idempotency-Key: resume-1' \
  'http://127.0.0.1:8000/api/v1/runs/RUN_UUID/resume?project_id=PROJECT_UUID'
uv run --locked python -m decisionflow.worker --once
```

Resume is idempotent and limited to two new resume requests per run. Failed
budget/deadline runs cannot resume. The worker checks leases before reservation
and before saving results; stale workers cannot change run progress or usage.

### Optional live Gemini diagnostic

The verified allowlist currently contains only `gemini-3.6-flash`. The official
[model page](https://aistudio.google.com/docs/models/gemini-3.6-flash) documents
structured output/function calling, and [Standard pricing](https://aistudio.google.com/docs/pricing#gemini-3.6-flash)
lists free-tier text input/output (checked 2026-11-16). This does not verify that
an arbitrary API key is unbilled. Use a non-billing-enabled AI Studio project and
synthetic, nonconfidential inputs; free-tier data may be used to improve Google's
products. No billing activation, paid fallback, or Google Search grounding is used.

Keep real credentials in a separate runtime outside agent access. In that runtime,
set `LLM_MODE=gemini` and supply `GEMINI_API_KEY`, then deliberately run:

```bash
uv run --locked python -m decisionflow.cli smoke-gemini --live --project-id PROJECT_UUID
```

The command announces a maximum of **two physical attempts**, with 512 output
tokens per call and no automatic retries. It checks structured output and tool
calling using the same durable gate and only processes its own job. Failure or
quota pause exits nonzero; inspect the printed run ID through the status endpoint.
The API also requires explicit `allow_live=true` for Gemini submissions. Existing
queued runs must match the worker's configured mode/project label.

The adapter explicitly uses the Developer API endpoint and supplied key, disables
SDK retries/automatic continuation/automatic function execution, and disables
ambient LangSmith tracing. Due to the installed LangChain SDK's backend selection,
`GOOGLE_GENAI_USE_VERTEXAI=true` or `GOOGLE_GENAI_USE_ENTERPRISE=true` fails closed;
remove those overrides for this runtime. No live smoke test is run by normal
tests, CI, readiness checks, or package imports.

## Checks

```bash
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked mypy
uv run --locked pytest
uv pip check
uv build
```

Default tests run with synthetic credentials, isolated environment settings, and
blocked socket connections. Integration tests are skipped unless a disposable
loopback PostgreSQL URL ending in `_test` is explicitly supplied. No Gemini key is
needed. To run the database suite, start a separate temporary database:

```bash
docker run -d --name decisionflow-integration-db \
  -e POSTGRES_USER=decisionflow -e POSTGRES_PASSWORD=synthetic-test-password \
  -e POSTGRES_DB=decisionflow_test -p 127.0.0.1:55432:5432 \
  --tmpfs /var/lib/postgresql/data \
  pgvector/pgvector:0.8.7-pg17-trixie@sha256:01215e09bd4bd582d20230e025b6c971deeeffee49ceef1aae167e839cb62a7e
# Wait for pg_isready to succeed, then run:
uv run --locked pytest --integration-db-url 'postgresql://decisionflow:synthetic-test-password@127.0.0.1:55432/decisionflow_test'
docker stop decisionflow-integration-db
docker rm decisionflow-integration-db
```

Integration tests migrate, truncate, downgrade/re-upgrade, and create a restricted
role in that database. Always use a disposable test server, never a database with
valuable data. The suite covers real PostgreSQL constraints, concurrent claims,
lease recovery and fencing, checkpoint readback, API lifecycle, runtime permissions,
and worker/CLI processes. Live Gemini tests require separate explicit opt-in.

GitHub Actions runs a locked install, dependency checks, Ruff, mypy, offline unit
and disposable PostgreSQL integration tests, package builds, and a runtime Docker
build. Actions and the database image are pinned to immutable revisions; PR jobs
receive no provider secrets and never call Gemini.

## Configuration and secrets

Configuration lives in `decisionflow.config.Settings` and is read only when
instantiated. Environment variables override the optional local `.env` file.
[.env.example](.env.example) lists the supported settings. Mock mode is the default;
selecting Gemini mode requires a nonempty `GEMINI_API_KEY`. Model calls occur only
in explicitly submitted diagnostic work. Configuration and health checks make no
model requests.

Never commit a real key or paste it into chat. `.env` is ignored by Git, but files
and environment variables remain readable by processes with workspace access.
For strict isolation from the coding agent, keep real credentials in a separate
runtime and run reviewed live tests there yourself. Secret values are masked in
normal settings representations/JSON; never log full settings or validation error
inputs. Secret masking does not provide access control.

External writes are disabled and cannot be enabled in this release. Application
rate limits are safety controls, not guarantees about Google's current quotas.

## Staged delivery

Each stage ends with relevant checks and a reviewable diff. The developer reviews
and commits it before the next stage begins. No automatic commits or publishing.


## Approved memory and conversation context

Apply `uv run alembic upgrade head` before starting the API/worker; this stage adds
migration `0008_memory_context`. Re-run `init-runtime-role` if your administrator
has not configured default grants for new tables.

All endpoints below require the operator bearer token. Create a candidate with a
client-generated UUID, then make an explicit, separate approval or rejection:

```bash
curl -X POST "$API_URL/api/v1/projects/$PROJECT_ID/memories" \
  -H "Authorization: Bearer $OPERATOR_API_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"id":"11111111-1111-4111-8111-111111111111","kind":"preference","content":"Prefer local PostgreSQL for persistence"}'

curl -X POST "$API_URL/api/v1/projects/$PROJECT_ID/memories/11111111-1111-4111-8111-111111111111/decision" \
  -H "Authorization: Bearer $OPERATOR_API_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"decision":"approved","actor":"local-operator","reason":"Reviewed project preference"}'
```

Candidate UUIDs and identical decisions are replay-safe; changing an existing
candidate/decision returns 409. `actor` records the operator's supplied label, not
a separately authenticated user identity. Pending/rejected entries never enter
memory selection. Preferences come directly from the operator. Other supported
kinds (`decision`, `research_summary`, `recommendation`) require `source_run_id`
and bind to the current published revision when proposed. An operator can approve
the candidate once that exact report revision is approved.

To change a preference, create a candidate with `supersedes_id` pointing to the
active memory, then approve it. The old version remains immutable and stops being
selected only after approval. List candidates, decisions and active flags using
`GET /api/v1/projects/{project_id}/memories?offset=0&limit=20` (maximum 100).
Selection considers at most the latest 64 approved active candidates, prioritizes
preferences, and lexically ranks matching historical research; it includes up to
eight memories with approval/report provenance. Historical memories are explicitly
marked as not freshly verified and never create evidence IDs.

Research submission freezes selected memories, the latest summary, and up to four
complete previous turns in the run's configuration. Later approvals or summaries
do not change that run's context during retries. Finishing a report atomically
records its user question and first executive summary, linked to the report by
run ID. Follow-up context uses the latest published executive summary and records
the prior run's review status at submission, so rejected drafts remain explicitly
labeled. A run produces one raw conversation turn once it first publishes a draft. A thread's active run
must be resolved before another run can use that thread. Approving or rejecting
the report releases the thread once the worker applies the decision.

After six completed turns, deterministic local compression creates an immutable
summary version covering all but the latest four. It quotes whole user/assistant
entries from at most 20 older turns within 2,000 ASCII-serialized bytes, records
omissions and source run IDs, and makes no model request. It may omit long turns
entirely. Raw turns, canonical reports and approved preferences remain authoritative;
this lossy convenience does not promise to retain every constraint or uncertainty.
Read paginated raw turns and recent summary versions at
`GET /api/v1/projects/{project_id}/threads/{thread_id}/context?after=0&limit=20`.
`after` is an exclusive turn sequence; summaries return newest first.

Prompt assembly preserves current policy, request and research evidence, then
adds approved memories, summary and complete recent turns as space permits.
It never slices paired turns or drops required research evidence to fit. The
default input target is 12,000 estimated tokens, with a 32,000-token context-window
allowance reserving the configured output limit and 1,024 tokens for thinking.
Sizing uses an explicitly marked ASCII-JSON-bytes/2 heuristic, not a provider token
count or a guaranteed upper bound. The existing stricter byte-based quota
reservation remains in force; actual provider usage is settled by the budget gate.
`context_assembled` events record the estimate without prompt contents. Required
context that cannot fit stops before provider dispatch with
`context_budget_exhausted`. Optional continuity may be omitted; approved memory is
never silently rewritten or deleted. Configure `CONTEXT_INPUT_TARGET`,
`CONTEXT_WINDOW_TOKENS`, and `CONTEXT_THINKING_RESERVE` before submission to freeze
new limits into the run.

For the implementation, read `services/memory.py`, `services/conversation.py`,
`services/context.py`, then `workflow/execution.py`. Memory decisions, raw turns and
summary versions reject updates in PostgreSQL. Downgrading with memory/history
requires explicit export/removal rather than silently discarding it.


Phase 3 end-to-end validation and the small labeled local retrieval check are
explained in [knowledge and continuity validation](docs/knowledge-evaluation.md).


## Minimal browser workspace

`./start.sh` now starts Streamlit alongside the API and worker. Open
**http://127.0.0.1:8501** (in Codespaces, privately forward port **8501**).
Enter your `OPERATOR_API_TOKEN` from `.env` in the password field. The UI sends
requests through the existing authenticated API; it does not expose the server's
stored token automatically. Keep the UI local/private.

Create/select a project, enter a question and start research. The selected run's
status refreshes every three seconds. View its report, evidence and JSON download,
then approve, reject or request a revision with feedback. Approved proposals can
be saved as local ticket drafts. Refresh the workspace to update history or start
a follow-up on a resolved conversation. History shows the latest 100 projects/runs.
Gemini research and revisions require explicit usage confirmation; mock mode uses
synthetic assessments. The UI also offers quota resume. It does not upload/index
documents or manage memory candidates; those API/demo flows remain available.

For separate UI startup against the default API:

```bash
uv run streamlit run src/decisionflow/ui/app.py --server.address 127.0.0.1 \
  --server.port 8501 --server.headless true --browser.gatherUsageStats false
```

Set `DECISIONFLOW_API_URL` in the UI process environment for another trusted
backend address. The launcher supplies its selected API port automatically.
