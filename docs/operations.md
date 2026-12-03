# Operating DecisionFlow

DecisionFlow is a trusted-operator application: one API, one worker, PostgreSQL
with pgvector, shared upload storage and an explicitly prepared local model cache.
Use private networking or an authenticated TLS reverse proxy. Bind host ports to
loopback by default; do not expose PostgreSQL publicly. Hosting remains manual.
There is no automatic paid deployment, external ticket publication or live-key
verification in this release.

## Start and check

For the default local setup, run `./start.sh` from the repository. It manages
configuration/bootstrap and supervises UI/API/worker shutdown; uv and Docker are
prerequisites. Ctrl+C preserves the database. `--port` changes the API port.
The launcher reads dotenv as configuration, never executes it as shell code, and
keeps administrator connection overrides confined to initialization subprocesses.
Open http://127.0.0.1:8501 and enter the operator token from `.env`.
Use `--ui-port` to change its port. The commands below remain available for custom deployments and troubleshooting.

Follow the README's database/runtime-role setup, then use separate terminals:

```bash
uv sync --locked
uv run alembic upgrade head
uv run python -m decisionflow.cli init-checkpoints
uv run python -m decisionflow.cli init-runtime-role
```

Run initialization with the migration administrator connection. Before starting
application processes, switch `DATABASE_URL` to the restricted runtime login.
Keep the API and worker on the same database, upload directory and model cache.
For host processes, use the loopback database port from `compose.local.yaml`.
For containers on the Compose network, use hostname `db`, not `127.0.0.1`.
Create the configured upload directory and keep it writable by the application.

```bash
uv run python -m decisionflow.cli doctor
uv run uvicorn decisionflow.api.app:create_app --factory \
  --host 127.0.0.1 --port 8000 --no-access-log
```

```bash
uv run python -m decisionflow.worker
```

`doctor` performs read-only readiness checks and verifies existing model artifacts.
It prints only database readiness, cache status, upload writability and configured
mode. It never downloads weights, prints connection strings or invokes a model.
Exit 1 indicates database readiness or upload storage needs attention. An absent
cache is reported separately: fixture-only research works, but indexing and
searching populated indexes require a verified cache.

`GET /health` is public liveness only. Authenticated `GET /health/ready` checks the
application migration, pgvector and checkpoint schema. A 503 is a dependency/setup
problem; do not repeatedly restart workers as a substitute for fixing it.

For containers, build `docker build -t decisionflow:local .`. Use the same image
for the API (default command) and worker (`python -m decisionflow.worker`). Provide
runtime configuration through a protected env file, join the database network,
mount the same upload volume at `/app/uploads`, and mount the prepared model cache
at `/app/.model-cache` (read-only after preparation). The image runs as UID 1000.
Use a read-only root filesystem with writable `/tmp` and the upload mount, drop
unneeded capabilities, and allocate a separate worker memory budget for its MCP
children. Start with one worker and the default one ONNX thread and bounded pools.
Run migrations explicitly before rolling out the application image.

## Complete mock demo

Start the API/worker in `LLM_MODE=mock`, export `OPERATOR_API_TOKEN` for the script,
then run:

```bash
uv run python scripts/demo.py
```

To include extraction, real cached CPU embeddings and document citations:

```bash
uv run python scripts/demo.py --documents
```

Prepare the cache beforehand using the README's explicit setup command. The demo
creates a new named project, submits research, approves its exact revision, saves
one selected ticket, explicitly promotes one selected memory, and completes a
follow-up on the same thread. It prints only resulting IDs. It never sends
`allow_live=true`, so a Gemini-configured server refuses research submission.
Mock semantic assessments remain synthetic even when the report cites real local
text. Demo data is deliberately retained for inspection; no existing project is
modified or deleted. A failed attempt can leave its demo project for diagnosis.

The API's authenticated `/docs` and `/openapi.json` describe the contracts. Revision
requests and rejection examples are in the README. The deterministic sample reports
are in `docs/examples/reports`; regenerate with
`uv run python -m decisionflow.workflow.evaluation --output-dir docs/examples/reports`.
Optional live diagnostics require a supplied key and the explicit README live-smoke
command; they are outside normal tests and can consume quota.

## Failure and recovery

| Symptom | Check/action |
| --- | --- |
| Readiness 503 | Check database reachability, `alembic upgrade head`, checkpoint initialization and runtime grants. |
| 401 | Match the operator token on client and API; do not print tokens in logs. |
| Upload/index failure | Inspect scoped document/index status; check shared storage, parser bounds and verified cache. Extraction is retained after index failure. |
| `paused_quota` | Wait for the provider cooldown, then explicitly resume with a new idempotency key. Budgets and active deadlines remain frozen. |
| `awaiting_review` | Fetch report revision and explicitly approve/reject/revise. No worker is held while waiting. |
| Review/action 409 | Fetch current revision and review history. Keep the same key only for an identical retry. |
| Ticket 503 after timeout | Retry the same selection and key; the draft may already have committed. |
| Worker interrupted | Restart it; expired jobs are reclaimed with lease fencing. Do not manually mark jobs succeeded or delete checkpoints. |
| `context_budget_exhausted` | Required prompt material did not fit. Review limits for a new run; existing evidence is not silently truncated. |

Stop the worker with SIGTERM and let it shut down before changing storage or taking
a coordinated backup. An interrupted claim remains reclaimable after its lease
expires. Avoid building images concurrently with tight-lease cold-model tests on
small machines; native model initialization can contend for CPU. Approval and local
action replay are durable, but an interrupted external model request can still be
counted as an ambiguous attempt rather than exactly once.

## Backup and restore

Back up the **whole database**, including `checkpoints`, and the configured upload
storage as one coordinated snapshot. Stop the API and worker first so a staged
upload cannot be written between snapshots. Keep the pinned source/image version,
lockfile and deployment configuration with the backup. Store credentials separately.
The model cache can be restored from a verified copy or rebuilt explicitly from its
pinned public artifacts. Protect backups as sensitive application data.

For the default local Compose database/admin name:

```bash
mkdir -p backups
chmod 700 backups
umask 077
docker compose exec -T db pg_dump -U decisionflow -d decisionflow -Fc > backups/decisionflow.dump
```

Copy the configured upload directory/volume into the same backup set while stopped.
Do not copy PostgreSQL's live data directory as a substitute for `pg_dump`.
Adapt names to your deployment. Dumps do not include login roles/passwords; preserve
role setup separately. Verify the archive with `pg_restore --list`.

Restore into a **new database**, keeping production intact. The target PostgreSQL
must have the compatible pgvector extension available:

```bash
docker compose exec -T db createdb -U decisionflow decisionflow_restore
docker compose exec -T db pg_restore -U decisionflow -d decisionflow_restore \
  --no-owner --no-privileges --exit-on-error < backups/decisionflow.dump
```

Restore the matching upload snapshot, point a stopped application at the restored
database and storage, reapply restricted runtime grants, and run `doctor`. Verify
report/revision counts, tickets, approved memory, document snapshots and checkpoint
readiness before enabling a worker. Test a retained report/read and a separately
created demo project before switching traffic. Schema downgrades that would discard
citations, history or local drafts are intentionally refused; export data and plan
compatibility explicitly instead of forcing a destructive downgrade.

## Routine checks

```bash
uv sync --locked
uv pip check
uv audit --locked
uv run ruff check .
uv run ruff format --check .
uv run mypy
uv run python -m decisionflow.workflow.evaluation
```

CI also runs disposable PostgreSQL integration tests, real MCP subprocess tests,
package builds and the runtime image build. `uv audit` queries OSV with package
names/versions; it does not send project documents or call Gemini. Advisory service
outages fail the check and should be retried. Investigate advisories and upgrade
compatible locked versions; do not blanket-ignore findings. Opt-in real embedding
tests use a previously verified cache, not a network download or model API.


## Final acceptance record (2026-12-02)

All 374 tests passed with disposable PostgreSQL/pgvector and the existing verified
model cache. The dependency audit reported no known vulnerabilities or adverse
project statuses across 107 packages. These are point-in-time results, not a
permanent security guarantee. No model API calls or embedding downloads were made.

The built image was run with a read-only root, no extra Linux capabilities, a
read-only cache and shared upload storage. The API used loopback port forwarding.
API/worker/database CPU quotas totaled two cores (0.5/1/0.5), with memory limits of
768 MiB/2 GiB/512 MiB. Sixty container samples across the demo runs observed these
individual memory maxima, including MCP children in the worker cgroup:

| Container | Sampled memory maximum |
| --- | ---: |
| API | 195.3 MiB |
| Worker and MCP children | 535.4 MiB |
| PostgreSQL | 225.2 MiB |

The sum of individual sampled maxima was 955.9 MiB, below the planned 6 GiB target.
Sampling can miss short peaks; this small mock workload is not a throughput or
maximum-corpus benchmark. The host was shared, not a dedicated two-core machine.
The successful document-backed flow used eight synthetic role attempts (four per
report), no quota, one selected local ticket, one selected approved memory and a
follow-up whose frozen context contained that memory and the prior turn.

A coordinated restore into a separate database/volume passed readiness and model
verification. Original/restored counts matched for runs, report revisions, tickets,
memory decisions, evidence and 31 saved checkpoints; restored upload file hashes
also matched. Test data included an earlier retained demo draft. The drill used
isolated administrator credentials; real deployments should follow the restricted
runtime-role setup above. Disposable containers and volumes were cleaned up after
validation; no application database was changed.
