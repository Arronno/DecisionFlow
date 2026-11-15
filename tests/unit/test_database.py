"""Configuration and dependency failure behavior without a database."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from pydantic import SecretStr, ValidationError
from sqlalchemy.exc import OperationalError

from decisionflow.api.app import create_app
from decisionflow.config import Settings
from decisionflow.persistence.database import Database


@pytest.mark.parametrize("url", ["sqlite:///test.db", "invalid", "postgresql://localhost"])
def test_database_url_rejected_without_exposing_credentials(url: str) -> None:
    with pytest.raises(ValidationError) as error:
        Settings(database_url=SecretStr(url))
    assert url not in str(error.value)


async def test_api_liveness_survives_database_failure() -> None:
    settings = Settings(operator_api_token=SecretStr("synthetic-token"))
    with patch("decisionflow.api.app.Database", autospec=True) as factory:
        database = factory.return_value
        database.ready = AsyncMock(return_value=False)
        database.close = AsyncMock()
        app = create_app(settings)
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client,
        ):
            assert (await client.get("/health")).status_code == 200
            response = await client.get(
                "/health/ready", headers={"Authorization": "Bearer synthetic-token"}
            )
            assert response.status_code == 503
            assert response.json() == {"status": "not_ready"}
        database.close.assert_awaited_once()


async def test_database_errors_are_safe_503() -> None:
    app = create_app(Settings(operator_api_token=SecretStr("synthetic-token")))
    with patch("decisionflow.services.projects.create_project", new_callable=AsyncMock) as create:
        app.state.database = object()
        create.side_effect = OperationalError("secret-sql", {}, ValueError("private-password"))
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://test"
        ) as client:
            response = await client.post(
                "/api/v1/projects",
                json={"name": "Test"},
                headers={"Authorization": "Bearer synthetic-token"},
            )
            assert response.status_code == 503
            assert response.json() == {"detail": "Database unavailable"}


async def test_readiness_timeout_is_bounded() -> None:
    database = Database(Settings(database_readiness_timeout_seconds=0.01))

    @asynccontextmanager
    async def slow_connect() -> AsyncIterator[None]:
        await asyncio.Event().wait()
        yield None

    with patch("sqlalchemy.ext.asyncio.AsyncEngine.connect", return_value=slow_connect()):
        assert not await asyncio.wait_for(database.ready(), timeout=0.5)
    await database.close()
