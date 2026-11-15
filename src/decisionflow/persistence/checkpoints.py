"""Explicit setup and bounded connection lifecycle for LangGraph checkpoints."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg import AsyncConnection
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row
from sqlalchemy.engine import make_url

from decisionflow.config import Settings


def checkpoint_conninfo(settings: Settings) -> str:
    url = make_url(settings.database_url.get_secret_value()).set(drivername="postgresql")
    return make_conninfo(
        url.render_as_string(hide_password=False),
        connect_timeout=settings.database_connect_timeout_seconds,
        options=(
            "-c search_path=checkpoints "
            f"-c statement_timeout={settings.database_statement_timeout_ms}"
        ),
    )


@asynccontextmanager
async def checkpoint_saver(settings: Settings) -> AsyncIterator[AsyncPostgresSaver]:
    # One dedicated connection per worker, separate from the small ORM pool.
    async with await AsyncConnection.connect(
        checkpoint_conninfo(settings), autocommit=True, prepare_threshold=0, row_factory=dict_row
    ) as connection:
        yield AsyncPostgresSaver(connection)


async def initialize_checkpoints(settings: Settings) -> None:
    async with checkpoint_saver(settings) as saver:
        await saver.setup()
