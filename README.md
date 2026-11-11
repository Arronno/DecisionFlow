# DecisionFlow

Multi-agent research and decision support with evidence-linked reports, bounded
Gemini workflows, and human review.

**Status:** Phase 1, Stage 1 — package and configuration foundation. The API,
workflow, database, and Gemini adapter will arrive in subsequent stages. See the
[implementation plan](IMPLEMENTATION_PLAN.md) for the approved architecture.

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

## Checks

```bash
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked mypy
uv run --locked pytest
uv pip check
uv build
```

Current tests run with synthetic credentials, isolated environment settings, and
blocked socket connections. No Gemini API key, database, or network is needed to
execute them after installing dependencies. Live tests will require explicit opt-in.

## Configuration and secrets

Configuration lives in `decisionflow.config.Settings` and is read only when
instantiated. Environment variables override the optional local `.env` file.
[.env.example](.env.example) lists the supported settings. Mock mode is the default;
selecting Gemini mode requires a nonempty `GEMINI_API_KEY`. This stage validates
configuration only and makes no LLM calls.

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
