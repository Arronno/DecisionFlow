"""Explicit administrator operation: provision a restricted runtime login."""

from psycopg import AsyncConnection, sql
from sqlalchemy.engine import make_url

from decisionflow.config import Settings


async def initialize_runtime_role(settings: Settings) -> None:
    password = settings.database_runtime_password
    if password is None or not password.get_secret_value().strip():
        raise ValueError("DATABASE_RUNTIME_PASSWORD is required for init-runtime-role")
    url = make_url(settings.database_url.get_secret_value()).set(drivername="postgresql")
    async with await AsyncConnection.connect(
        url.render_as_string(hide_password=False),
        connect_timeout=settings.database_connect_timeout_seconds,
        options=f"-c statement_timeout={settings.database_statement_timeout_ms}",
    ) as connection:
        exists = await connection.execute(
            "SELECT 1 FROM pg_roles WHERE rolname = 'decisionflow_app'"
        )
        if await exists.fetchone() is None:
            await connection.execute("CREATE ROLE decisionflow_app")
        await connection.execute(
            sql.SQL(
                "ALTER ROLE decisionflow_app LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE "
                "NOREPLICATION NOINHERIT PASSWORD {}"
            ).format(sql.Literal(password.get_secret_value()))
        )
        await connection.execute(
            sql.SQL("GRANT CONNECT ON DATABASE {} TO decisionflow_app").format(
                sql.Identifier(str(url.database))
            )
        )
        for schema in ("public", "checkpoints"):
            identifier = sql.Identifier(schema)
            await connection.execute(
                sql.SQL("GRANT USAGE ON SCHEMA {} TO decisionflow_app").format(identifier)
            )
            await connection.execute(
                sql.SQL(
                    "GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA {} "
                    "TO decisionflow_app"
                ).format(identifier)
            )
            await connection.execute(
                sql.SQL(
                    "ALTER DEFAULT PRIVILEGES IN SCHEMA {} GRANT SELECT, INSERT, UPDATE, DELETE "
                    "ON TABLES TO decisionflow_app"
                ).format(identifier)
            )
        await connection.execute(
            "REVOKE INSERT, UPDATE, DELETE ON alembic_version FROM decisionflow_app"
        )
        await connection.execute(
            "REVOKE INSERT, UPDATE, DELETE ON checkpoints.checkpoint_migrations "
            "FROM decisionflow_app"
        )
