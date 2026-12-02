"""Explicit initialization and diagnostic operations; no automatic migrations."""

import argparse
import asyncio
import json
from uuid import UUID, uuid4

from sqlalchemy import select

from decisionflow.config import Settings
from decisionflow.llm.diagnostic import execute as execute_diagnostic
from decisionflow.persistence.checkpoints import initialize_checkpoints
from decisionflow.persistence.database import Database
from decisionflow.persistence.models import Job
from decisionflow.persistence.queue import Queue
from decisionflow.persistence.roles import initialize_runtime_role
from decisionflow.services.runs import read, submit
from decisionflow.worker import process_claim


async def execute(args: argparse.Namespace) -> None:
    settings = Settings()
    if args.command == "doctor":
        from decisionflow.operations import diagnose

        result = await diagnose(settings)
        print(json.dumps(result, sort_keys=True))
        if not result["database_ready"] or not result["uploads_writable"]:
            raise SystemExit(1)
        return
    if args.command == "prepare-embeddings":
        from decisionflow.knowledge.embedding_model import prepare

        path = await asyncio.to_thread(prepare, settings.embedding_cache_directory)
        print(f"Verified local embedding cache: {path}")
        return
    if args.command == "init-checkpoints":
        await initialize_checkpoints(settings)
        print("Checkpoint schema initialized")
        return
    if args.command == "init-runtime-role":
        await initialize_runtime_role(settings)
        print("Runtime role initialized")
        return
    if args.command == "smoke-gemini":
        if not args.live or settings.llm_mode != "gemini":
            raise ValueError("smoke-gemini requires --live and LLM_MODE=gemini")
        settings = settings.model_copy(update={"llm_max_output_tokens": 512})
        print(
            "LIVE Gemini smoke: at most 2 physical attempts, "
            "512 output tokens per call; consumes quota.",
            flush=True,
        )
    database = Database(settings)
    try:
        if not await database.ready():
            raise RuntimeError("Database not ready")
        if args.command in ("diagnostic-run", "smoke-gemini"):
            live = args.command == "smoke-gemini"
            question = (
                "Return a short diagnostic acknowledgement; do not perform research."
                if live
                else args.question
            )
            run = await submit(
                database, args.project_id, question, args.key, allow_live=live, smoke=live
            )
            print(f"Diagnostic run: {run.id}", flush=True)
            if live:
                async with database.sessions() as session:
                    job_id = await session.scalar(select(Job.id).where(Job.run_id == run.id))
                claim = await Queue(database).claim(f"smoke-{uuid4().hex}", job_id=job_id)
                if claim is None:
                    raise RuntimeError("Diagnostic job could not be claimed")
                await process_claim(
                    Queue(database), claim, lambda c: execute_diagnostic(database, c)
                )
                status = await read(database, run.project_id, run.id)
                print(f"Smoke status: {status['status']}")
                if status["status"] != "succeeded":
                    raise RuntimeError("Smoke did not succeed")
            return
        job_id = await Queue(database).enqueue(args.project_id, args.key)
        print(f"Diagnostic job: {job_id}")
    finally:
        await database.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("doctor", help="Read-only sanitized readiness diagnostics")
    commands.add_parser("prepare-embeddings")
    commands.add_parser("init-checkpoints")
    commands.add_parser("init-runtime-role")
    diagnostic = commands.add_parser("enqueue-diagnostic")
    diagnostic.add_argument("--project-id", type=UUID, required=True)
    diagnostic.add_argument("--key", required=True, help="Stable deduplication key")
    model = commands.add_parser("diagnostic-run")
    model.add_argument("--project-id", type=UUID, required=True)
    model.add_argument("--key", required=True)
    model.add_argument("--question", default="Verify the diagnostic adapter")
    smoke = commands.add_parser("smoke-gemini")
    smoke.add_argument("--live", action="store_true", required=True)
    smoke.add_argument("--project-id", type=UUID, required=True)
    smoke.add_argument("--key", default=f"smoke-{uuid4().hex}")
    args = parser.parse_args()
    try:
        asyncio.run(execute(args))
    except Exception:
        parser.exit(
            1, "Operation failed; check database configuration, migrations, and arguments.\n"
        )


if __name__ == "__main__":
    main()
