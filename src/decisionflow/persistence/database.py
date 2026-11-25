"""Bounded async connections; importing this module never connects."""

import asyncio

from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine

from decisionflow.config import Settings

SCHEMA_REVISION = "0007_knowledge_retrieval"


class Database:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        url = make_url(settings.database_url.get_secret_value()).set(
            drivername="postgresql+psycopg"
        )
        self.engine: AsyncEngine = create_async_engine(
            url,
            pool_size=settings.database_pool_size,
            max_overflow=0,
            pool_timeout=settings.database_connect_timeout_seconds,
            pool_pre_ping=True,
            hide_parameters=True,
            connect_args={
                "connect_timeout": settings.database_connect_timeout_seconds,
                "options": f"-c statement_timeout={settings.database_statement_timeout_ms}",
            },
        )
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)

    async def close(self) -> None:
        await self.engine.dispose()

    async def ready(self) -> bool:
        from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

        try:
            async with asyncio.timeout(self.settings.database_readiness_timeout_seconds):
                async with self.engine.connect() as connection:
                    revision = await connection.scalar(
                        text("SELECT version_num FROM alembic_version")
                    )
                    vector = await connection.scalar(
                        text("SELECT EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'vector')")
                    )
                    checkpoint = await connection.scalar(
                        text("SELECT max(v) FROM checkpoints.checkpoint_migrations")
                    )
                    return bool(
                        revision == SCHEMA_REVISION
                        and vector
                        and checkpoint == len(AsyncPostgresSaver.MIGRATIONS) - 1
                    )
        except Exception:
            # No exception text: connection failures can contain credentials/hostnames.
            return False
