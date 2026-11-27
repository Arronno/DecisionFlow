# Knowledge and continuity validation

Phase 3 connects document ingestion, local CPU embeddings, project-scoped search,
exact citations, approved memory and conversation context. Its final acceptance
check follows two research turns through an interrupted worker and restart.

`tests/integration/test_knowledge_retrieval.py` contains the end-to-end check:

1. Extract and index a document, explicitly approve a project preference, then
   finish a research report and record its conversation turn.
2. Mark the first report rejected in the test harness and submit a follow-up on
   the same thread. Interactive report resolution is still Phase 4 work.
3. Interrupt execution immediately after the follow-up's knowledge collection is
   committed, before its graph node finishes.
4. Index a replacement document revision and approve a replacement preference.
5. Expire the original lease, create a fresh database client and reclaim the job.
6. Finish the report using the original pinned citations and frozen continuity.
   Check the rejected status on the prior draft, four provider-role reservations,
   unchanged collection payload, and exactly two total conversation turns.

This uses synthetic roles and vectors to isolate persistence/recovery behavior.
It demonstrates orchestration and provenance, not the quality of model reasoning.
Existing tests also cover project isolation, historical version filtering, empty
result replay, missing model files, exact PDF offsets, concurrent collection and
memory supersession, summaries, context overflow and migration protection.

## Small real-model ranking check

`tests/fixtures/knowledge_retrieval.json` holds three short English documents about
worker leases, document embeddings and gardening, with one labeled query each.
The opt-in integration test uses the existing verified MiniLM cache, real
extraction/indexing and pgvector search. Its gates are top-1 accuracy **3/3** and
recall@3 **3/3**, with every returned score meeting the configured threshold.
These gates passed locally; similarity is not factual support or confidence.
This tiny corpus does not establish general retrieval quality, multilingual
performance, robustness to adversarial text, or suitability for another corpus.

## Run the checks

Use a disposable loopback PostgreSQL database whose name ends in `_test`.
The test fixture truncates application tables; never point it at application data.
Normal CI runs synthetic tests without downloading models:

```bash
uv run pytest tests -q --integration-db-url "$TEST_DATABASE_URL"
```

To include real local ranking and the other real-model checks, explicitly supply
an already prepared cache:

```bash
uv run pytest tests -q \
  --integration-db-url "$TEST_DATABASE_URL" \
  --embedding-cache "$PWD/.model-cache"
```

Without the cache option, real-model tests skip. Neither command downloads model
weights or makes live Gemini requests. Model setup is a separate explicit action
documented in the README. The research mock remains synthetic even when it cites
real local documents. No new dependencies, migration or service are needed for
this final Phase 3 validation milestone.
