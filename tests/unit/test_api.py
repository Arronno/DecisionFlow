"""Exercise the HTTP boundary without sockets, credentials, or a database."""

import io
import json
import logging
from uuid import UUID

import httpx
import pytest
from fastapi import FastAPI
from pydantic import SecretStr

from decisionflow.api.app import create_app
from decisionflow.config import Settings
from decisionflow.logging import JsonFormatter

TOKEN = "synthetic-operator-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture
def app() -> FastAPI:
    return create_app(Settings(operator_api_token=SecretStr(TOKEN)))


@pytest.mark.parametrize("token", [None, "", "   "])
def test_api_requires_token(token: str | None) -> None:
    with pytest.raises(ValueError, match="OPERATOR_API_TOKEN is required"):
        create_app(Settings(operator_api_token=SecretStr(token) if token is not None else None))


def test_operator_token_masked() -> None:
    settings = Settings(operator_api_token=SecretStr(TOKEN))
    assert TOKEN not in repr(settings)
    assert TOKEN not in settings.model_dump_json()


async def test_health_readiness_and_docs(app: FastAPI) -> None:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app), base_url="http://test"
    ) as client:
        assert (await client.get("/health")).json() == {"status": "ok"}
        for path in ("/health/ready", "/docs", "/openapi.json", "/future"):
            response = await client.get(path)
            assert response.status_code == 401
            assert response.headers["www-authenticate"] == "Bearer"
        assert (await client.get("/health/ready", headers=AUTH)).status_code == 503
        docs = await client.get("/docs", headers=AUTH)
        assert docs.status_code == 200
        assert "spec: {" in docs.text
        assert "url: '/openapi.json'" not in docs.text
        assert TOKEN not in docs.text
        schema = (await client.get("/openapi.json", headers=AUTH)).json()
        assert schema["security"] == [{"OperatorToken": []}]
        assert schema["paths"]["/health"]["get"]["security"] == []
        assert (await client.get("/future", headers=AUTH)).status_code == 404


@pytest.mark.parametrize("authorization", ["", "Basic abc", "Bearer wrong", "Bearer", "Bearer é"])
async def test_invalid_credentials(app: FastAPI, authorization: str) -> None:
    headers = [(b"authorization", authorization.encode("utf-8"))]
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app), base_url="http://test"
    ) as client:
        assert (await client.get("/health/ready", headers=headers)).status_code == 401


async def test_duplicate_credentials_rejected(app: FastAPI) -> None:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app), base_url="http://test"
    ) as client:
        response = await client.get(
            "/health/ready", headers=[("Authorization", f"Bearer {TOKEN}")] * 2
        )
        assert response.status_code == 401


async def test_request_ids_errors_and_safe_logs(app: FastAPI) -> None:
    @app.get("/failure/{item}")
    async def failure(item: str) -> None:
        raise RuntimeError(f"sensitive-exception-{item}")

    output = io.StringIO()
    handler = logging.StreamHandler(output)
    handler.setFormatter(JsonFormatter())
    logger = logging.getLogger("decisionflow")
    logger.addHandler(handler)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://test"
        ) as client:
            response = await client.get(
                "/failure/private-path?key=private-query",
                headers={**AUTH, "X-Request-ID": "test-request_1"},
            )
            assert response.status_code == 500
            assert response.json() == {"detail": "Internal server error"}
            assert response.headers["x-request-id"] == "test-request_1"
            for candidate in ("bad id", "x" * 65, ""):
                response = await client.get("/health", headers={"X-Request-ID": candidate})
                UUID(response.headers["x-request-id"])
            response = await client.get("/private-unknown?secret=hidden", headers=AUTH)
            assert response.status_code == 404
        logs = output.getvalue()
        for secret in (
            TOKEN,
            "private-path",
            "private-query",
            "sensitive-exception",
            "private-unknown",
        ):
            assert secret not in logs
        entries = [json.loads(line) for line in logs.splitlines()]
        assert entries[0]["route"] == "/failure/{item}"
        assert entries[0]["error_type"] == "RuntimeError"
        assert entries[0]["request_id"] == "test-request_1"
        assert entries[0]["status"] == 500
        assert entries[-1]["route"] == "unmatched"
    finally:
        logger.removeHandler(handler)
