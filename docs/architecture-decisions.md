# Architecture decisions

| Decision | Reason and consequence |
| --- | --- |
| Modular monolith with API/worker and PostgreSQL queue | Keeps deployment small; bounded pools and one worker limit throughput deliberately. |
| Typed LangGraph roles with one shared model | Separates planning, analysis, verification and synthesis without separate model fleets; checkpoints persist bounded JSON. |
| Strict model/provider budgets and explicit live opt-in | No paid fallback; quota pauses and ambiguous attempts remain visible. Free tiers provide no production SLA. |
| Curated/user sources | Avoids requiring paid general search; coverage is limited to configured sources and local knowledge. |
| Local 384-dimensional ONNX embeddings and exact pgvector search | Keeps document embedding local and ranking inspectable; model setup needs disk/network once and large corpora need later tuning. |
| Separate evidence, checkpoints, raw continuity and approved memory | Historical drafts are not automatically reusable requirements or freshly verified evidence. Summaries are lossy conveniences. |
| Official MCP SDK over local stdio | No additional public server; scoped launch, exact schemas and shared services enforce permissions. |
| Revision-bound reviews and explicit local actions | Approval cannot target a stale draft; ticket and memory selections remain explicit. External issue publishing is excluded. |
| Trusted operator with private networking | Bearer authentication and project scoping serve a local/private application; public multi-user identity and tenancy are outside this release. |

The accepted scope and test mapping remain in `IMPLEMENTATION_PLAN.md`. Citation
provenance and structural checks do not guarantee factual truth. The small retrieval
corpus is a ranking check, not a broad semantic benchmark. Live Gemini behavior has
not been validated with a real key during automated acceptance.
