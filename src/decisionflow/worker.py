"""One active job per worker, with fenced diagnostic and research handlers."""

import asyncio
import logging
import signal
from collections.abc import Awaitable, Callable
from contextlib import suppress
from uuid import uuid4

from decisionflow.config import Settings
from decisionflow.knowledge.embedding_model import LocalEmbedder
from decisionflow.knowledge.indexing import execute as execute_indexing
from decisionflow.knowledge.worker import execute as execute_ingestion
from decisionflow.llm.diagnostic import execute as execute_diagnostic
from decisionflow.llm.gate import LostClaim, owned
from decisionflow.logging import configure_logging
from decisionflow.persistence.database import Database
from decisionflow.persistence.queue import Claim, Queue
from decisionflow.workflow.execution import execute as execute_research

logger = logging.getLogger("decisionflow.worker")
Handler = Callable[[Claim], Awaitable[None]]


class LeaseLost(LostClaim):
    pass


async def diagnostic(claim: Claim) -> None:
    """No external effects; the fenced successful job row is the durable result."""


async def process_claim(queue: Queue, claim: Claim, handler: Handler = diagnostic) -> bool:
    async def renew() -> None:
        while True:
            await asyncio.sleep(queue.database.settings.worker_lease_seconds / 3)
            if not await queue.heartbeat(claim):
                raise LeaseLost

    async def execute() -> None:
        await handler(claim)

    work = asyncio.create_task(execute())
    heartbeat = asyncio.create_task(renew())
    try:
        done, _ = await asyncio.wait((work, heartbeat), return_when=asyncio.FIRST_COMPLETED)
        if heartbeat in done:
            await heartbeat
        await work
        return await queue.finish(claim)
    except asyncio.CancelledError:
        # Leave the claim to expire; another worker can reclaim it safely.
        raise
    except LostClaim:
        logger.warning("worker_lease_lost")
        return False
    except Exception:
        logger.error("worker_handler_failed")
        return await queue.finish(claim, "handler_failed", delay_seconds=min(2**claim.attempt, 60))
    finally:
        work.cancel()
        heartbeat.cancel()
        await asyncio.gather(work, heartbeat, return_exceptions=True)


async def serve(settings: Settings, stop: asyncio.Event, once: bool = False) -> None:
    database = Database(settings)
    try:
        if not await database.ready():
            raise RuntimeError("Database is not ready; run migrations and init-checkpoints")
        queue = Queue(database)
        embedder = LocalEmbedder(settings.embedding_cache_directory, settings.embedding_threads)
        owner = f"worker-{uuid4().hex}"
        while not stop.is_set():
            claim = await queue.claim(owner)
            if claim is not None:
                metadata = {
                    "job_id": str(claim.id),
                    "project_id": str(claim.project_id),
                    "attempt": claim.attempt,
                }
                logger.info("job_claimed", extra=metadata)
                if claim.kind not in ("diagnostic", "run", "ingestion", "indexing", "review"):
                    await queue.finish(claim, "unsupported_job", delay_seconds=60)
                    logger.warning("job_handler_unavailable", extra=metadata)
                else:
                    if claim.kind == "indexing":

                        async def indexing_handler(claim: Claim) -> None:
                            await execute_indexing(database, claim, embedder)

                        task = asyncio.create_task(process_claim(queue, claim, indexing_handler))
                    elif claim.kind == "ingestion":

                        async def ingestion_handler(claim: Claim) -> None:
                            await execute_ingestion(database, claim)

                        task = asyncio.create_task(process_claim(queue, claim, ingestion_handler))
                    elif claim.kind in ("run", "review"):

                        async def model_handler(claim: Claim) -> None:
                            async with database.sessions.begin() as session:
                                run, _ = await owned(session, claim)
                                research = run.effective_config.get("workflow") == "research"
                            if claim.kind == "review" or research:
                                await execute_research(database, claim, embedder=embedder)
                            else:
                                await execute_diagnostic(database, claim)

                        task = asyncio.create_task(process_claim(queue, claim, model_handler))
                    else:
                        task = asyncio.create_task(process_claim(queue, claim))
                    stopping = asyncio.create_task(stop.wait())
                    try:
                        await asyncio.wait((task, stopping), return_when=asyncio.FIRST_COMPLETED)
                        if stop.is_set():
                            task.cancel()
                        result = (await asyncio.gather(task, return_exceptions=True))[0]
                        logger.info(
                            "job_attempt_finished",
                            extra={
                                **metadata,
                                "status": "finalized" if result is True else "interrupted",
                            },
                        )
                    finally:
                        task.cancel()
                        stopping.cancel()
                        await asyncio.gather(task, stopping, return_exceptions=True)
                if once:
                    return
            elif once:
                return
            else:
                with suppress(TimeoutError):
                    await asyncio.wait_for(stop.wait(), timeout=settings.worker_poll_seconds)
    finally:
        await database.close()


async def main(once: bool = False) -> None:
    configure_logging()
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(signum, stop.set)
    try:
        await serve(Settings(), stop, once)
    except Exception:
        logger.error("worker_unavailable")
        raise SystemExit(1) from None


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true", help="Process at most one available job")
    asyncio.run(main(parser.parse_args().once))
