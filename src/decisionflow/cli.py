"""Explicit initialization and diagnostic operations; no automatic migrations."""

import argparse
import asyncio
from uuid import UUID

from decisionflow.config import Settings
from decisionflow.persistence.checkpoints import initialize_checkpoints
from decisionflow.persistence.database import Database
from decisionflow.persistence.queue import Queue
from decisionflow.persistence.roles import initialize_runtime_role


async def execute(args: argparse.Namespace) -> None:
    settings = Settings()
    if args.command == "init-checkpoints":
        await initialize_checkpoints(settings)
        print("Checkpoint schema initialized")
        return
    if args.command == "init-runtime-role":
        await initialize_runtime_role(settings)
        print("Runtime role initialized")
        return
    database = Database(settings)
    try:
        if not await database.ready():
            raise RuntimeError("Database not ready")
        job_id = await Queue(database).enqueue(args.project_id, args.key)
        print(f"Diagnostic job: {job_id}")
    finally:
        await database.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init-checkpoints")
    commands.add_parser("init-runtime-role")
    diagnostic = commands.add_parser("enqueue-diagnostic")
    diagnostic.add_argument("--project-id", type=UUID, required=True)
    diagnostic.add_argument("--key", required=True, help="Stable deduplication key")
    args = parser.parse_args()
    try:
        asyncio.run(execute(args))
    except Exception:
        parser.exit(
            1, "Operation failed; check database configuration, migrations, and arguments.\n"
        )


if __name__ == "__main__":
    main()
