# DecisionFlow

Multi-agent research and decision support with evidence-linked reports, bounded
Gemini workflows, and human review.

**Status:** Phase 1, Stage 4 — PostgreSQL persistence, projects/threads, durable
job queue, and checkpoint initialization. Research workflows and the Gemini
adapter arrive in subsequent stages. See the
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

The API and worker each allow at most three ORM connections by default. A future
active checkpoint saver uses one dedicated connection, for a default combined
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
This stage executes only diagnostic jobs; run/ingestion kinds are reserved for
later handlers and fail with bounded retries if inserted manually. Diagnostic
completion changes the durable job status to `succeeded`; it makes no model call.

Workers claim one job at a time using short `FOR UPDATE SKIP LOCKED` transactions,
renew the lease every third of its duration, and use a fresh token for each claim.
The lease defaults to 30 seconds and attempts default to three. Retries are delayed
and capped. SIGINT/SIGTERM cancels current work and leaves its claim to expire;
a restarted worker reclaims it after expiry. Old tokens cannot renew or finish a
new claim. Exhausted jobs become `failed`. Future handlers must also fence and
make their own business writes idempotent; queue leasing alone cannot guarantee
exactly-once external calls.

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
and worker/CLI processes. Live Gemini tests will require separate explicit opt-in.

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
