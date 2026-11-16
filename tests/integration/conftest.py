"""Explicitly opted-in disposable PostgreSQL database; never the normal app DB."""

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from pydantic import SecretStr
from sqlalchemy import text

from decisionflow.config import Settings
from decisionflow.persistence.checkpoints import initialize_checkpoints
from decisionflow.persistence.database import Database

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
async def database(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Database]:
    url = request.config.getoption("integration_db_url")
    monkeypatch.setenv("DATABASE_URL", url)
    await asyncio.to_thread(command.upgrade, Config(str(ROOT / "alembic.ini")), "head")
    settings = Settings(database_url=SecretStr(url), worker_lease_seconds=6)
    await initialize_checkpoints(settings)
    database = Database(settings)
    async with database.engine.begin() as connection:
        await connection.execute(
            text(
                "TRUNCATE jobs, run_events, llm_attempts, runs, threads, projects, "
                "quota_windows, provider_gates CASCADE"
            )
        )
    try:
        yield database
    finally:
        await database.close()
