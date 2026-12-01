# Research workflow

The graph supports injected synthetic or Gemini roles and persisted source tools.
The standalone demo remains entirely synthetic and offline. Phase 2, Stage 4 connects the
graph to the worker and scoped research API; existing diagnostic runs keep their
Phase 1 path.

```mermaid
flowchart TD
    Start --> Prepare[Validate scope and deadline]
    Prepare --> Planner
    Planner --> External[External source collection]
    Planner --> Knowledge[Project document retrieval via MCP stdio]
    External --> Join[Join both branches]
    Knowledge --> Join
    Join --> Analysis
    Analysis --> Verification
    Verification --> Route{Useful repair within limits?}
    Route -->|yes| Repair[Targeted requests; increment round]
    Repair --> External
    Repair --> Knowledge
    Route -->|no| Synthesis
    Synthesis --> Validate[Validate report and stored excerpts]
    Validate --> Ready[Pause for operator review]
    Ready -->|approve| Approved
    Ready -->|reject| Rejected
    Ready -->|revise with feedback| Synthesis
```

Planner, analysis, verification, and synthesis are separate adapter calls.
Collection, joining, routing, reference checks, and snapshot validation are
ordinary Python. Branches write separate channels and the join waits for both.
Evidence IDs deduplicate deterministically; conflicting evidence/source metadata
is rejected. Known source failures/timeouts preserve successful sibling evidence.
Unexpected infrastructure failures propagate and leave checkpointed work resumable.

The fixtures cover successful evidence, a missing knowledge source, one useful
repair, contradictory sources, and insufficient evidence. A contradiction or
unsupported critical fact forces abstention. Citation occurrence is checked
against supplied snapshots; fixture semantic assessments do not establish truth.
Synthesis cannot replace verified analysis, assessments, coverage, evidence,
references, timestamps, or the usage snapshot.

## Limits and recovery

Default limits are 12 mock role calls, eight tool requests, one research repair
round, 60 seconds per node operation, and a 600-second execution deadline.
Malformed role output permits at most one schema-repair invocation per node.
The independent LangGraph recursion limit is 64. A repair is skipped when there
is insufficient remaining tool/role budget; unresolved critical facts still
produce abstention. Exhausted execution budgets and role/snapshot timeouts return
structured failure states. Cancellation is checked before and after operations;
external task cancellation propagates so its unfinished node can resume.

Every workflow requires an explicit checkpointer. `ExecutionScope` combines the
project, conversation thread, and run UUIDs into the checkpoint key, isolating
new runs on an existing conversation. The graph uses synchronous checkpoint
durability and enforces the original scope, question, prompt version, and limits
when loading state. Completed branches/steps are retained during error recovery.
Use `ResearchWorkflow.run(resume=True)` with the same scope and checkpointer;
a fresh invocation cannot silently overwrite an existing execution.

The CLI demo explicitly uses `InMemorySaver`, which loses state on process exit.
The PostgreSQL integration test rebuilds the graph with fresh checkpointer
connections and resumes a failed parallel branch without rerunning its successful
sibling or planner. Production callers can pass the existing `checkpoint_saver`
context. Phase 2, Stage 4 adds queue lease fencing and durable provider reservations.
The worker enables a LangGraph interrupt after validation. The standalone demo
ends at the report-ready state.

The standalone mock role-call counters describe completed graph node updates,
not physical attempts. Production worker execution uses a separate durable ledger
for every physical attempt, including failures, ambiguous requests and repairs.
Missing provider token counts remain unknown. Source snapshots stay outside graph
checkpoint state in the [persisted source adapter](../src/decisionflow/research/tools.py).
See [research tools](research-tools.md) for network policy and storage.

## Durable worker and API

`POST /api/v1/research/runs` accepts the same project/thread/question/allow_live
shape as diagnostic submission and requires an `Idempotency-Key` header. Submission
atomically creates the run, job and queued event. Replays return the same run;
changing workflow, question, thread or live consent under the same key returns 409.
Only one active run is allowed on a thread. Every endpoint requires the operator
token; project IDs scope lookups within this single-operator deployment.

`GET /api/v1/research/runs/{id}?project_id={uuid}` returns status, ordered events
and durable usage, omitting internal role response caches. The `/report` suffix
returns a validated `DecisionBrief` with its `Report-Revision` header once the
brief is persisted. Missing reports return 409 and mismatched project/run lookups
return 404.

`POST /api/v1/research/runs/{id}/review?project_id={uuid}` accepts the latest
published revision and an `approve`, `reject`, or `revise` decision. Revision
requests require feedback. An `Idempotency-Key` identifies the request within the
run. The API commits the review, queue job and event together, allowing one
accepted decision per revision. `GET /api/v1/research/runs/{id}/reviews?project_id={uuid}`
returns the history in revision order.

The worker resumes the same checkpoint and verifies its report matches the
published brief. Approval and rejection consume no inference budget. A revision
returns to synthesis with the previous draft's editable sections, operator
feedback, and the existing verified material. Validation checks the new brief
against the same evidence, analysis, verification, references, and coverage.
The next validated revision is persisted and waits for review. Earlier versions
can be read by passing `revision` to the report endpoint.

Time spent awaiting an operator is excluded from the active deadline. The run's
remaining role, provider, token and time limits apply to synthesis. A quota pause
uses the existing resume endpoint. If the worker crashes after checkpointing
the new report, the next claim publishes the stored draft. Migration
`0010_report_revisions` retains previous reviews and backfills the initial report
as revision 1. Earlier drafts with a completed validation checkpoint remain usable.

The worker dispatches by the run's frozen workflow identity. Research runs compile
the graph with PostgreSQL checkpoints under a project/thread/run key. Checkpoint
and pending-write commits hold the job row lock after checking the current lease
owner/token/expiry, so a stale worker cannot advance replacement work. Tools check
ownership before and after collection; model reservations and report finalization
are fenced too. Worker heartbeat failure cancels in-flight work. Unexpected local
infrastructure errors leave graph work pending and use the queue's bounded retry;
a graceful worker shutdown leaves its claim to expire and be reclaimed.

Every role response is saved under its role/round/schema-repair key before graph
checkpoint advancement. Revised synthesis includes the target revision in that key. Recovery reuses completed responses, including a crash
between the model response transaction and the graph checkpoint. A crash after the
final graph checkpoint can still finalize the run without repeating model calls.
Responses with no recorded result stay conservatively charged as ambiguous; the
provider slot remains blocked through its uncertainty margin. Exactly-once remote
provider delivery is not promised after an ambiguous network/process failure.

The PostgreSQL gate enforces the original physical-call/input/output budgets,
provider-wide concurrency/rate limits and active-time deadline. Input reservations
include role instructions, contract schema and serialized context. Actual usage,
when provided, is retained even for a rejected response and may stop the run if it
exceeds the reservation. The report's usage is filled by deterministic server code
after synthesis, not accepted as a model accounting claim. Schema/JSON repairs
consume physical attempts. The conservative default input budget can stop a larger
report or retry; increasing it is an explicit operator setting for a new run.

Quota or retryable provider failures pause explicitly rather than sleeping inside
a graph node. Read `stop_reason` and `next_retry_at`, then POST the same run's
`/resume?project_id={uuid}` with a fresh idempotency key after its retry time. Resume
is limited to two and preserves all original budgets, completed checkpoints and
source evidence. A virtual graph clock counts the durable active allowance;
explicit pause time is excluded. Downtime after an unannounced process crash is
conservatively counted until the next worker recovers the claim.

Mock mode creates no HTTP or Gemini client: it uses mock roles and a fixture fetcher
through the actual project-scoped source/evidence persistence service. Mock output
always declares its synthetic scope. Gemini mode requires the existing explicit
live consent, configured key and allowlisted model. Role prompts are distinct, and
all question/source/prior-output data is placed in an untrusted user payload.
There is one SDK request per invocation, with hidden retries, continuation and
server-side function execution disabled. Research collection is dispatched from
validated planner/verification contracts, not an autonomous model tool loop.
The separate Stage 3 LangChain tool dispatcher remains available for explicit
linked tool-call integration.

Limits and research policy are snapshotted without secrets. A provider mode/label
change fails the run before dispatch. Current host restrictions intersect the
original allowlist and current resource limits can tighten the frozen fetch limits;
resuming cannot silently broaden network permission. No live Gemini or external
research requests are made by the test suite.

## Local MCP transport

The worker starts the installed Python interpreter with
`-I -m decisionflow.mcp.server` for each knowledge search that has no saved
collection. The child receives the configured database connection, the scoped
project/thread/run, and the local retrieval settings. The SDK's platform
environment allowlist applies and the child skips the application dotenv file.
The worker uses the official SDK v2 to initialize the stdio session, discover
all four tools (three reads and one approval-gated local write), and compare both advertised schemas with the installed
contracts before mapping a tool into LangChain.

The worker sends only `search_knowledge_base` from the graph. Document excerpts
and approved-decision history are available to the scoped client as read tools.
The server validates arguments and checks the run and project on each call.
The operator ticket endpoint separately calls `create_draft_ticket`; the research
graph does not issue writes. The tool locks the run and verifies the exact approved
revision and proposal before committing the local draft, replay record and event.
A response lost after commit can be retried without duplicating the draft.
Knowledge searches use the same retrieval service as the REST endpoint.
The worker still checks every returned citation against its immutable scoped
chunk and uses the current lease when it commits evidence and the collection.
Recovery reuses the committed collection, including empty results.

The local client serializes calls, bounds results, and applies a deadline across
startup and exchange. The graph's existing per-run tool budget covers knowledge
and external research calls. Cancellation closes the SDK session and reaps the
child. Tool errors return bounded categories, allowing the graph to retain
evidence from the other research branch. The subprocess can load its own local
embedding model when indexed documents are present.

Run the read-tool stdio and workflow check against a disposable PostgreSQL
database with pgvector:

```bash
uv run --locked pytest tests/integration/test_knowledge_retrieval.py \
  --integration-db-url "$TEST_DATABASE_URL" -k real_stdio
```

Pass `--embedding-cache /path/to/verified-cache` and use `-k real_mcp` to verify
a real model-backed citation through the production worker.

## Phase 2 acceptance evaluation

The labeled `phase2-synthetic-v1` suite is a deterministic acceptance check, with
five cases and ten explicit outcome/count checks per case, plus full report
contract validation and exact excerpt occurrence against source snapshots.
It does not measure a model's semantic judgment, live-provider reliability, or
internet coverage. Role assessments and source contents are deliberately synthetic.

| Case | Expected coverage | Decision | Assessment | Sources | Role calls | Tool requests | Research rounds |
| --- | --- | --- | --- | ---: | ---: | ---: | ---: |
| Complete | complete | recommend | supported | 1 | 4 | 2 | 0 |
| Partial | partial | recommend with limitation | supported | 1 | 4 | 2 | 0 |
| Contradictory | insufficient_evidence | abstain | contradicted | 2 | 4 | 2 | 0 |
| Insufficient | insufficient_evidence | abstain | unsupported | 0 | 4 | 2 | 0 |
| Targeted repair | complete | recommend | supported after follow-up | 1 | 6 | 3 | 1 |

Run the offline acceptance command (also run in CI):

```bash
uv run --locked python -m decisionflow.workflow.evaluation
```

Failure exits nonzero. Output lists the observed coverage, decision, evidence count,
and role/tool/repair counts. The independent labels reject wrong-but-valid reports
and excess repair calls. Each case uses an isolated in-memory checkpointer, fixed
scope IDs and a fixed synthetic date. Offline report usage is zero physical provider
attempts with unknown actual tokens; role-call counts measure fixture invocations.

Recreate the checked-in sample artifacts:

```bash
uv run --locked python -m decisionflow.workflow.evaluation --output-dir docs/examples/reports
```

Samples: [complete](examples/reports/complete.json),
[partial](examples/reports/partial.json),
[contradictory](examples/reports/contradictory.json),
[insufficient](examples/reports/insufficient.json), and
[repair](examples/reports/repair.json). Tests compare these JSON artifacts against
fresh results, so output drift requires an intentional sample update and review.
The synthetic date and fixture URLs are not claims of current external research.

The full acceptance tests use actual authenticated ASGI routes and the normal
worker dispatch/lease handler with a disposable PostgreSQL database. Only role
responses, DNS and external HTTP are replaced. The source-fetch policy, streaming
HTML extraction, project-scoped persistence, hashes, checkpoints, job completion,
durable reservations and report reads execute through their real implementations.
Scenario fixtures stay in tests; there is no public API switch to change outcomes
or disable budgets. The partial case simulates a failed knowledge placeholder;
the contradictory case collects two opposing source texts. The repair case has no
initial evidence and obtains one source after a bounded follow-up.

```bash
uv run --locked pytest tests/workflow/test_research_evaluation.py
uv run --locked pytest tests/integration/test_research_acceptance.py \
  --integration-db-url 'postgresql://decisionflow:synthetic-research-password@127.0.0.1:55432/decisionflow_test'
```

The second command requires an already running, disposable loopback database whose
name ends in `_test`. Integration fixtures migrate it and clear its data; never
point tests at application data. Use the existing PostgreSQL test setup and a
synthetic password matching the container. Normal `pytest` skips database tests
unless that explicit option is supplied.

Database cases declare a 100,000-token conservative input-reservation cap to cover
full-schema estimates for six calls. This is test configuration, not a change to
the 60,000-token production default or a measurement of provider tokenization.
Every persisted attempt is checked against the declared cap. Final report usage
must match ledger sums, with four physical mock attempts normally or six for repair;
missing actual provider token counts remain unknown. Tests also verify stable
report reads, ordered run events, wrong-project denial, source hashes/locators,
terminal job leases, and completed checkpoints.

Two negative end-to-end cases attempt to publish fabricated excerpts and recommend
an alternative on a contradicted critical premise. Both finish failed and expose
no report through the API. The fabricated excerpt is rejected by stored-snapshot
validation; the unsupported recommendation consumes at most one synthesis schema
repair. These checks supplement the existing SSRF, prompt-boundary, provenance,
budget, quota, stale-claim and crash-recovery tests.

Phase 2 is complete against these synthetic acceptance criteria. Phase 3, Stage 4
now connects project-scoped document retrieval and citations;
Phase 3, Stage 5 adds explicit operator memory decisions, frozen continuity,
versioned extractive summaries and prompt budgeting (see the README).
Phase 4 adds checkpointed report approval, rejection, revision, and MCP stdio
retrieval, and explicit approved local ticket materialization. Selected approved
report memory uses the existing candidate/decision boundary. Phase 4 is complete;
broader operational hardening remains Phase 5. A real-key Gemini
smoke and real semantic-quality evaluation have not been performed; all current
model adapter tests use in-memory HTTP responses.

## Code reading order

1. `domain/research.py`: artifact schemas and report consistency rules.
2. `workflow/state.py`: bounded state, scope checks, and evidence reducers.
3. `workflow/contracts.py`: execution scope, limits, and role/tool boundaries.
4. `workflow/mock.py`: explicit synthetic scenarios.
5. `workflow/graph.py`: nodes, fan-out/join, routing, guards, and validation.
6. `workflow/execution.py`: fenced checkpoints, role response cache and worker execution.
7. `workflow/roles.py`: role-specific Gemini prompts and single-attempt calls.
8. `api/research.py`: scoped submission, status, report and resume routes.
9. `workflow/demo.py`: standalone offline runner.
10. `workflow/evaluation.py`: independent outcome labels, acceptance runner and sample exports.
11. `tests/integration/test_research_acceptance.py`: API-to-report matrix and negative cases.

Run `uv run --locked pytest tests/workflow -v` for graph behavior, including
parallel scheduling, bounded repair, invalid outputs, timeout/cancellation,
provenance checks, and memory checkpoint recovery. The existing opt-in database
suite additionally exercises the PostgreSQL graph checkpointer.

Implementation follows the official [Graph API](https://docs.langchain.com/oss/python/langgraph/graph-api)
and [persistence](https://docs.langchain.com/oss/python/langgraph/persistence) interfaces.
