"""Read-only diagnostics with no connection strings, exception text or downloads."""

import asyncio
import os

from decisionflow.config import Settings
from decisionflow.knowledge.embedding_model import verify_cache
from decisionflow.knowledge.errors import DocumentError
from decisionflow.persistence.database import Database


async def diagnose(settings: Settings) -> dict[str, str | bool]:
    database = Database(settings)
    try:
        ready = await database.ready()
    finally:
        await database.close()
    try:
        await asyncio.to_thread(verify_cache, settings.embedding_cache_directory)
        model = "verified"
    except DocumentError:
        model = "missing_or_invalid"
    uploads = settings.upload_directory
    return {
        "database_ready": ready,
        "embedding_cache": model,
        "uploads_writable": uploads.is_dir() and os.access(uploads, os.W_OK),
        "llm_mode": settings.llm_mode,
        "live_calls_made": False,
    }
