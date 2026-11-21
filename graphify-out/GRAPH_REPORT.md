# Graph Report - DecisionFlow  (2026-11-21)

## Corpus Check
- 74 files · ~43,676 words
- Verdict: corpus is large enough that graph structure adds value.
- Unclassified: 9 file(s) not represented in the graph (top: (none) 5, .example 1, .ini 1)

## Summary
- 952 nodes · 2865 edges · 49 communities (36 shown, 13 thin omitted)
- Extraction: 77% EXTRACTED · 23% INFERRED · 0% AMBIGUOUS · INFERRED: 665 edges (avg confidence: 0.92)
- Token cost: 0 input · 0 output

## Graph Freshness
- Built from commit: `18cd1646`
- Run `git rev-parse HEAD` and compare to check if the graph is stale.
- Run `graphify update .` after code changes (no API cost).

## Community Hubs (Navigation)
- ResearchWorkflow
- FetchPolicy
- pytest
- app.py
- Settings
- adapters.py
- api/research.py
- services/runs.py
- asyncio
- test_model_runs.py
- checks
- test_adapters.py
- db
- ProviderFailure
- test_research_execution.py
- Claim
- gate.py
- graph.py
- DecisionFlow implementation plan
- test_research_acceptance.py
- execution.py
- Database
- test_research_sources.py
- domain/research.py
- model_validator
- tools.py
- PersistedResearchTools
- FencedSaver
- DecisionFlow
- database.py
- evaluation.py
- Safe research collection
- worker.py
- 12. Implementation milestones and acceptance gates
- fixture_id
- Research workflow — Phase 2
- services
- 3. Gemini integration and dependency baseline
- 1. Scope and critical assessment
- 4. LangGraph state and execution
- diagnostic_echo
- decisionflow

## God Nodes (most connected - your core abstractions)
1. `Database` - 87 edges
2. `ResearchWorkflow` - 67 edges
3. `Settings` - 61 edges
4. `MockResearchRoles` - 44 edges
5. `ProviderFailure` - 38 edges
6. `Queue` - 37 edges
7. `MockResearchTools` - 37 edges
8. `read()` - 36 edges
9. `execute()` - 33 edges
10. `ResearchState` - 32 edges

## Surprising Connections (you probably didn't know these)
- `Configuration and secrets` --references--> `Settings`  [INFERRED]
  README.md → src/decisionflow/config.py
- `Durable worker and API` --references--> `DecisionBrief`  [INFERRED]
  docs/research-workflow.md → src/decisionflow/domain/research.py
- `Limits and recovery` --references--> `checkpoint_saver()`  [INFERRED]
  docs/research-workflow.md → src/decisionflow/persistence/checkpoints.py
- `Limits and recovery` --references--> `ExecutionScope`  [INFERRED]
  docs/research-workflow.md → src/decisionflow/workflow/contracts.py
- `test_operator_token_masked()` --uses--> `Settings`  [INFERRED]
  tests/unit/test_api.py → src/decisionflow/config.py

## Import Cycles
- None detected.

## Communities (49 total, 13 thin omitted)

### Community 0 - "ResearchWorkflow"
Cohesion: 0.08
Nodes (39): WorkflowLimits, demonstrate(), ResearchWorkflow, WorkflowStopped, MockResearchRoles, MockResearchTools, ResearchState, test_postgres_graph_recovers_with_new_connection_and_compilation() (+31 more)

### Community 1 - "FetchPolicy"
Cohesion: 0.06
Nodes (25): Download, FetchPolicy, ResearchFailure, resolve(), SafeFetcher, Snapshot, TextExtractor, FixtureFetcher (+17 more)

### Community 2 - "pytest"
Cohesion: 0.08
Nodes (32): DecisionBrief, assess(), evaluate(), validate_state(), isolated_environment(), no_network(), pytest_addoption(), pytest_collection_modifyitems() (+24 more)

### Community 3 - "app.py"
Cohesion: 0.06
Nodes (18): create_app(), docs(), schema(), RequestBoundary, configure_logging(), JsonFormatter, test_api_database_lifecycle_and_validation(), test_research_api_idempotency_scope_report_and_diagnostic_compatibility() (+10 more)

### Community 4 - "Settings"
Cohesion: 0.06
Nodes (13): execute(), main(), Settings, checkpoint_conninfo(), checkpoint_saver(), initialize_checkpoints(), initialize_runtime_role(), test_defaults_require_no_credentials() (+5 more)

### Community 5 - "adapters.py"
Cohesion: 0.07
Nodes (12): Fetch policy, classify_error(), DiagnosticSummary, DiscoveryArguments, dispatch_tool_calls(), FetchArguments, research_tool_schemas(), call() (+4 more)

### Community 6 - "api/research.py"
Cohesion: 0.09
Nodes (16): create_project(), create_thread(), database_for(), ProjectInput, ProjectOutput, ThreadInput, ThreadOutput, report() (+8 more)

### Community 7 - "services/runs.py"
Cohesion: 0.13
Nodes (22): Base, Evidence, Identity, Job, LLMAttempt, Project, QuotaWindow, Run (+14 more)

### Community 8 - "asyncio"
Cohesion: 0.17
Nodes (17): Queue, main(), serve(), expire(), project_id(), test_cli_and_worker_process(), test_deduplication_and_concurrent_claims(), test_exhausted_job_updates_only_active_run() (+9 more)

### Community 9 - "test_model_runs.py"
Cohesion: 0.16
Nodes (25): MockAdapter, ProviderGate, read(), claimed(), test_budgets_stop_before_dispatch(), test_cancelled_call_retains_reservation_and_cooldown(), test_concurrent_gate_reservations_allow_only_one_provider_request(), test_crash_reservation_remains_counted_and_ambiguous() (+17 more)

### Community 10 - "checks"
Cohesion: 0.07
Nodes (29): env, runs-on, services, steps, timeout-minutes, LANGCHAIN_TRACING_V2, LANGSMITH_TRACING, LLM_MODE (+21 more)

### Community 11 - "test_adapters.py"
Cohesion: 0.17
Nodes (14): GeminiAdapter, tool_result(), settings(), test_ambient_backend_switch_fails_closed(), test_daily_quota_metadata_and_retry_info(), test_gemini_structured_and_tools_use_one_request_each(), respond(), test_invalid_structured_output_is_rejected() (+6 more)

### Community 12 - "db"
Cohesion: 0.09
Nodes (22): command, cpus, environment, healthcheck, image, mem_limit, restart, shm_size (+14 more)

### Community 13 - "ProviderFailure"
Cohesion: 0.15
Nodes (12): ProviderFailure, Result, GeminiResearchRoles, role_messages(), invoke(), invoke(), test_negative_usage_rejected(), test_malformed_json_reaches_bounded_graph_repair_with_usage_preserved() (+4 more)

### Community 14 - "test_research_execution.py"
Cohesion: 0.16
Nodes (18): process_claim(), execute(), renew(), claimed(), test_budget_failure_is_terminal_and_report_unavailable(), test_changed_provider_configuration_stops_before_roles_or_tools(), test_completed_report_recovers_if_final_run_commit_was_interrupted(), test_expired_deadline_is_terminal_before_side_effects() (+10 more)

### Community 15 - "Claim"
Cohesion: 0.19
Nodes (8): Adapter, build_adapter(), estimated_input(), execute(), Gate, Claim, ResearchRoles, DurableRoles

### Community 16 - "gate.py"
Cohesion: 0.26
Nodes (7): Halt, owned(), remaining(), Reservation, stop(), execute(), guard()

### Community 17 - "graph.py"
Cohesion: 0.16
Nodes (4): UsageSummary, ExecutionScope, EvidenceMap, merge_evidence()

### Community 18 - "DecisionFlow implementation plan"
Cohesion: 0.11
Nodes (18): 10. Reliability and security details, 11. Repository layout, 13. Test matrix and CI, 14. Planned setup and operation commands, 15. ADRs and tradeoffs to record, 16. Completion mapping, 17. Sources and validation notes, 2. Proposed architecture (+10 more)

### Community 19 - "test_research_acceptance.py"
Cohesion: 0.17
Nodes (8): FetchRequest, ScenarioTools, test_invalid_report_is_withheld_at_api_boundary(), collect(), handler(), invoke(), test_submission_to_persisted_report_acceptance(), scenario_handler()

### Community 20 - "execution.py"
Cohesion: 0.15
Nodes (3): ResearchTools, ExecutionHalted, FencedTools

### Community 21 - "Database"
Cohesion: 0.20
Nodes (8): lifespan(), ready(), Database, model_handler(), database(), test_checkpoint_readback_and_readiness(), test_downgrade_and_clean_reupgrade(), test_readiness_timeout_is_bounded()

### Community 22 - "test_research_sources.py"
Cohesion: 0.28
Nodes (13): request(), response(), setup_tools(), test_cache_replay_project_scope_and_immutable_snapshots(), handler(), test_concurrent_fetches_share_evidence(), handler(), test_cross_project_fk_and_scope_authorization() (+5 more)

### Community 23 - "domain/research.py"
Cohesion: 0.24
Nodes (12): Abstention, Alternative, Analysis, Claim, ClaimAssessment, Contract, DiscoveryRequest, DraftTicket (+4 more)

### Community 25 - "tools.py"
Cohesion: 0.33
Nodes (4): EvidenceRef, ResearchError, SourceReference, EvidenceBatch

### Community 28 - "DecisionFlow"
Cohesion: 0.15
Nodes (13): API startup and health, Checks, Configuration and secrets, DecisionFlow, Development setup, Docker Compose database, Durable research API, Initialization, persistence, and runtime image (+5 more)

### Community 30 - "evaluation.py"
Cohesion: 0.29
Nodes (3): main(), Expectation, main()

### Community 31 - "Safe research collection"
Cohesion: 0.29
Nodes (4): Configuration and use, Reading order, Safe research collection, Snapshots, evidence and cache

### Community 32 - "worker.py"
Cohesion: 0.29
Nodes (3): LostClaim, diagnostic(), LeaseLost

### Community 33 - "12. Implementation milestones and acceptance gates"
Cohesion: 0.33
Nodes (6): 12. Implementation milestones and acceptance gates, Phase 1 — Foundation (4–5 days), Phase 2 — Agent orchestration (5–6 days), Phase 3 — Knowledge and memory (5–7 days), Phase 4 — MCP and human approval (3–5 days), Phase 5 — Reliability and portfolio polish (3–7 days)

### Community 35 - "Research workflow — Phase 2"
Cohesion: 0.40
Nodes (5): Code reading order, Durable worker and API, Limits and recovery, Phase 2 acceptance evaluation, Research workflow — Phase 2

### Community 36 - "services"
Cohesion: 0.50
Nodes (3): ports, services, db

### Community 37 - "3. Gemini integration and dependency baseline"
Cohesion: 0.50
Nodes (4): 3. Gemini integration and dependency baseline, Dependency candidates, Model and provider decision, Quota policy

### Community 38 - "1. Scope and critical assessment"
Cohesion: 0.67
Nodes (3): 1. Scope and critical assessment, Assumptions and boundaries, Complexity deliberately avoided

### Community 39 - "4. LangGraph state and execution"
Cohesion: 0.67
Nodes (3): 4. LangGraph state and execution, Graph, Typed state schema

### Community 40 - "diagnostic_echo"
Cohesion: 0.67
Nodes (3): Model-backed diagnostic runs, Optional live Gemini diagnostic, diagnostic_echo()

## Knowledge Gaps
- **1 isolated node(s):** `decisionflow`
  These have ≤1 connection - possible missing edges or undocumented components. (Counts symbols only; 315 node(s) total have ≤1 connection when file, concept and rationale nodes are included.)
- **13 thin communities (<3 nodes) omitted from report** — run `graphify query` to explore isolated nodes.

## Suggested Questions
_Questions this graph is uniquely positioned to answer:_

- **Why does `Settings` connect `Settings` to `worker.py`, `FetchPolicy`, `pytest`, `app.py`, `adapters.py`, `services/runs.py`, `asyncio`, `test_adapters.py`, `ProviderFailure`, `Claim`, `execution.py`, `Database`, `tools.py`, `PersistedResearchTools`, `FencedSaver`, `DecisionFlow`, `database.py`?**
  _High betweenness centrality (0.107) - this node is a cross-community bridge._
- **Are the 61 inferred relationships involving `Database` (e.g. with `database_for()` and `research_run()`) actually correct?**
  _`Database` has 61 INFERRED edges - model-reasoned connections that need verification._
- **What connects `decisionflow` to the rest of the system?**
  _1 weakly-connected nodes found - possible documentation gaps or missing edges._
- **Should `ResearchWorkflow` be split into smaller, more focused modules?**
  _Cohesion score 0.08406361570918533 - nodes in this community are weakly interconnected._
- **Why does `Database` connect `Database` to `worker.py`, `FetchPolicy`, `ResearchWorkflow`, `app.py`, `Settings`, `api/research.py`, `services/runs.py`, `asyncio`, `test_model_runs.py`, `test_research_execution.py`, `Claim`, `gate.py`, `execution.py`, `test_research_sources.py`, `tools.py`, `PersistedResearchTools`, `FencedSaver`, `database.py`?**
  _High betweenness centrality (0.099) - this node is a cross-community bridge._
- **Are the 35 inferred relationships involving `ResearchWorkflow` (e.g. with `Analysis` and `DecisionBrief`) actually correct?**
  _`ResearchWorkflow` has 35 INFERRED edges - model-reasoned connections that need verification._
- **Should `FetchPolicy` be split into smaller, more focused modules?**
  _Cohesion score 0.057971014492753624 - nodes in this community are weakly interconnected._