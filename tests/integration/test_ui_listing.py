"""Minimal UI discovery endpoints retain authentication and project scoping."""

from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr

from decisionflow.api.app import create_app
from decisionflow.services.projects import create_project
from decisionflow.services.runs import submit

pytestmark = pytest.mark.integration


async def test_project_and_research_history_listing(database):
    first = await create_project(database, "First", "")
    second = await create_project(database, "Second", "")
    research = await submit(database, first.id, "Own research", "r1", workflow="research")
    await submit(database, first.id, "Diagnostic", "d1")
    await submit(database, second.id, "Other research", "r2", workflow="research")
    app = create_app(database.settings.model_copy(update={"operator_api_token": SecretStr("test")}))
    headers = {"Authorization": "Bearer test"}
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client,
    ):
        assert (await client.get("/api/v1/projects")).status_code == 401
        assert (
            await client.get("/api/v1/research/runs", params={"project_id": str(first.id)})
        ).status_code == 401
        projects = await client.get("/api/v1/projects", headers=headers, params={"limit": 1})
        assert projects.json()[0]["id"] == str(second.id)
        assert (
            await client.get("/api/v1/projects", headers=headers, params={"limit": 101})
        ).status_code == 422
        runs = await client.get(
            "/api/v1/research/runs", headers=headers, params={"project_id": str(first.id)}
        )
        assert [item["id"] for item in runs.json()] == [str(research.id)]
        assert "effective_config" not in runs.json()[0]
        page = await client.get(
            "/api/v1/research/runs",
            headers=headers,
            params={"project_id": str(first.id), "offset": 1},
        )
        assert page.json() == []
        assert (
            await client.get(
                "/api/v1/research/runs", headers=headers, params={"project_id": str(uuid4())}
            )
        ).status_code == 404
