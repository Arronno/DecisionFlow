# DecisionFlow

Multi-agent research and decision support with evidence-linked reports, bounded
Gemini workflows, and human review.

**Status:** Phase 1, Stage 3 — API foundation, authentication, health, and logging.
Persistence, workflows, and the Gemini adapter will arrive in subsequent stages. See the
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

Application tables and Alembic migrations arrive in Stage 4. PostgreSQL role
separation will be added alongside application database access; the initial
`POSTGRES_USER` is a local development administrator.

`docker compose stop` and `docker compose down` preserve the named database volume.
Avoid `docker compose down --volumes`, which destroys its data. Data survives
container rebuilds/restarts but not deletion of the Codespace itself; backups and
restore procedures will be documented before persistent project data is introduced.

Build and inspect the separate runtime image:

```bash
docker build --target runtime -t decisionflow:local .
docker run --rm --env-file .env -p 127.0.0.1:8000:8000 decisionflow:local
docker run --rm decisionflow:local python -c "from decisionflow.config import Settings; print(Settings().llm_mode)"
```

The runtime image installs only locked runtime dependencies, runs as `app`, and
contains no local `.env` files or development caches. Its default command
starts the API on port 8000 and requires `OPERATOR_API_TOKEN`. Python, uv, and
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
returns 503 until Stage 4 implements database/schema checks. Project and workflow
endpoints are not implemented yet. For `/docs`, use a browser client that can
attach the Authorization header; the schema is embedded, and Swagger's Authorize
button sets the token for API calls. Swagger assets load from a public CDN.

Responses include `X-Request-ID`; callers may supply 1–64 letters, digits,
underscores, or hyphens. Other values are replaced with a generated ID. JSON
request logs contain the ID, method, matched route template, status, duration,
and exception class when relevant. Headers, bodies, raw paths, query strings,
and exception messages are excluded. Keep `--no-access-log` to avoid Uvicorn's
separate URL logging. CORS is closed by default.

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
