"""Operational diagnostics expose statuses, never private configuration."""

import json

import pytest
from pydantic import SecretStr

from decisionflow.config import Settings
from decisionflow.operations import diagnose


@pytest.mark.parametrize("ready", [False, True])
async def test_doctor_is_sanitized_and_model_cache_is_optional(tmp_path, monkeypatch, ready):
    closed = False

    class FakeDatabase:
        def __init__(self, settings):
            pass

        async def ready(self):
            return ready

        async def close(self):
            nonlocal closed
            closed = True

    monkeypatch.setattr("decisionflow.operations.Database", FakeDatabase)
    result = await diagnose(
        Settings(
            database_url=SecretStr("postgresql://private:do-not-print@localhost/private"),
            operator_api_token=SecretStr("secret-token"),
            upload_directory=tmp_path,
            embedding_cache_directory=tmp_path / "missing",
        )
    )
    assert result["database_ready"] is ready
    assert result["uploads_writable"] is True
    assert result["embedding_cache"] == "missing_or_invalid"
    assert result["live_calls_made"] is False
    assert closed
    assert "private" not in json.dumps(result) and "secret" not in json.dumps(result)
