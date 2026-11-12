# DecisionFlow

Multi-agent research and decision support with evidence-linked reports, bounded
Gemini workflows, and human review.

**Status:** Phase 1, Stage 2 — package foundation and container environment. The API,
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

## Codespaces / VS Code Dev Containers

Create a GitHub Codespace from this repository, or use **Dev Containers: Reopen in
Container** in VS Code. If this Codespace was created before Stage 2, commit your
work first and use **Codespaces: Rebuild Container** to apply the configuration.
An actual Codespaces rebuild is a separate user action; building its Compose
services from a terminal does not change the current editor environment.

The devcontainer starts the Python `dev` service and a healthy PostgreSQL 17 service
with pgvector 0.8.7. It installs locked development dependencies using `uv sync
--locked`. Development runs as the non-root `app` user. Its virtual environment
lives at `/home/app/.venv`, separate from any host `.venv`. Target resources are
2 CPU cores and 8 GB RAM; configured service caps total 2 cores and 4.5 GB RAM.

Database access **inside the devcontainer** uses `db:5432`. The supplied `PG*`
environment variables let `psql` connect without specifying a URL:

```bash
psql -X -v ON_ERROR_STOP=1 -c "SELECT extversion FROM pg_extension WHERE extname = 'vector';"
psql -X -v ON_ERROR_STOP=1 -c "SELECT '[1,2,3]'::vector <-> '[1,2,4]'::vector AS distance;"
```

Expected results: extension version `0.8.7` and distance `1`. No Gemini key is needed.
Git, SSH client, and PostgreSQL client tools are included. Docker is managed by the
host; its socket is not mounted into the development container.

## Docker Compose from a host terminal

These commands require Docker Engine and Compose on the host (outside the custom
devcontainer). Start only the database with:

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
host port. Never mark a database port public in Codespaces. The devcontainer uses
the internal service hostname and does not need this override.

To exercise the development container without reopening the editor:

```bash
docker compose -f compose.yaml -f .devcontainer/compose.yaml up -d --build --wait
docker compose -f compose.yaml -f .devcontainer/compose.yaml exec dev uv sync --locked
docker compose -f compose.yaml -f .devcontainer/compose.yaml exec dev uv run --locked pytest
docker compose -f compose.yaml -f .devcontainer/compose.yaml stop
```

Only run one of these development modes at a time; they share a Compose project
and database volume. Stop containers before switching configurations.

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
docker run --rm decisionflow:local
docker run --rm decisionflow:local python -c "from decisionflow.config import Settings; print(Settings().llm_mode)"
```

The runtime image installs only locked runtime dependencies, runs as `app`, and
contains no local `.env` files or development caches. Its current default command
prints Python's version; the API command arrives in Stage 3. Python, uv, and
pgvector images are pinned by digest; refresh those references deliberately when
upgrading, then repeat container checks.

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
