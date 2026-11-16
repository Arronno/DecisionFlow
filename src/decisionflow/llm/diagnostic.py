"""Two bounded diagnostic steps; no research or general tool execution."""

import asyncio
import random
from collections.abc import Awaitable, Callable
from time import perf_counter

from decisionflow.llm.adapters import Adapter, Node, ProviderFailure, build_adapter, estimated_input
from decisionflow.llm.gate import Gate, Halt
from decisionflow.persistence.database import Database
from decisionflow.persistence.queue import Claim


async def execute(
    database: Database,
    claim: Claim,
    adapter: Adapter | None = None,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    jitter: Callable[[], float] = random.random,
) -> None:
    gate = Gate(database)
    client = adapter
    try:
        while True:
            status, node_name, question = await gate.state(claim)
            if status not in ("queued", "running"):
                return
            node: Node = "tool_call" if node_name == "tool_call" else "structured"
            try:
                reservation = await gate.reserve(claim, node, estimated_input(question))
            except Halt:
                # A retry timestamp survived a worker crash. Preserve it as a quota pause.
                await gate.pause_pending(claim)
                return
            if reservation is None:
                return
            started = perf_counter()
            result = None
            failure = None
            try:
                if client is None:
                    config = reservation.config
                    settings = database.settings.model_copy(
                        update={
                            "llm_mode": config["mode"],
                            "gemini_model": config["model"],
                            "llm_max_output_tokens": config["output_per_call"],
                            "llm_request_timeout_seconds": config["request_timeout"],
                        }
                    )
                    client = build_adapter(settings)
                available = reservation.timeout - (perf_counter() - started)
                if available <= 0:
                    raise TimeoutError
                async with asyncio.timeout(available):
                    result = await client.invoke(node, question)
            except asyncio.CancelledError:
                # A reservation without a recorded response remains counted and ambiguous.
                raise
            except ProviderFailure as exc:
                failure = exc
            except TimeoutError:
                failure = ProviderFailure("timeout", True, ambiguous=True)
            except Exception:
                failure = ProviderFailure("adapter_failed")
            retry_delay = min(2 ** min(reservation.failures, 5), 30) + jitter()
            again = await gate.settle(
                claim,
                reservation,
                result,
                failure,
                int((perf_counter() - started) * 1000),
                retry_delay,
            )
            if again:
                await sleep(max(retry_delay, failure.retry_after or 0) if failure else retry_delay)
    finally:
        if client is not None and adapter is None:
            await client.close()
