# Research workflow — Phase 2, Stage 2

This stage executes a real LangGraph graph with synthetic roles and tool results.
It does not fetch URLs or perform model inference. Existing API diagnostic runs
continue to use the Phase 1 worker path; graph/API/worker wiring is Stage 4.

```mermaid
flowchart TD
    Start --> Prepare[Validate scope and deadline]
    Prepare --> Planner
    Planner --> External[External fixture evidence]
    Planner --> Knowledge[Knowledge placeholder]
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
    Validate --> Ready[Report ready for future human review]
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
context, but worker leases and provider dispatch are not wired into this graph yet.
The final report-ready state is a graph endpoint, not a human-review interrupt.

Mock role-call counters describe completed graph node updates. A node interrupted
before its checkpoint can replay; these counters are not a durable provider-attempt
ledger. Stage 4 must route live adapters through the existing PostgreSQL reservation
gate and worker lease checks. This stage has no live research-role adapter and
records no fabricated provider token usage. Source snapshots stay in the tool
boundary, outside checkpoint state; production snapshot persistence is implemented by the Stage 3
[`PersistedResearchTools`](../src/decisionflow/research/tools.py) adapter.
See [research tools](research-tools.md) for network policy and storage.

## Code reading order

1. `domain/research.py`: artifact schemas and report consistency rules.
2. `workflow/state.py`: bounded state, scope checks, and evidence reducers.
3. `workflow/contracts.py`: execution scope, limits, and role/tool boundaries.
4. `workflow/mock.py`: explicit synthetic scenarios.
5. `workflow/graph.py`: nodes, fan-out/join, routing, guards, and validation.
6. `workflow/demo.py`: standalone offline runner.

Run `uv run --locked pytest tests/workflow -v` for graph behavior, including
parallel scheduling, bounded repair, invalid outputs, timeout/cancellation,
provenance checks, and memory checkpoint recovery. The existing opt-in database
suite additionally exercises the PostgreSQL graph checkpointer.

Implementation follows the official [Graph API](https://docs.langchain.com/oss/python/langgraph/graph-api)
and [persistence](https://docs.langchain.com/oss/python/langgraph/persistence) interfaces.
