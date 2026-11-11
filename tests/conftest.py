"""Keep tests independent from developer credentials, local .env, and networking."""

import socket
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import patch

import pytest

from decisionflow.config import Settings


@pytest.fixture(autouse=True)
def isolated_environment(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for field_name in Settings.model_fields:
        monkeypatch.delenv(field_name.upper(), raising=False)
        monkeypatch.delenv(field_name.lower(), raising=False)
    # Settings normally reads .env relative to cwd. Tests always start in a clean
    # temporary directory so a developer's local file is never read.
    monkeypatch.chdir(tmp_path)


@pytest.fixture(autouse=True)
def no_network() -> Iterator[None]:
    def denied(*args: object, **kwargs: object) -> None:
        raise AssertionError("Network access is disabled in unit tests")

    with (
        patch.object(socket.socket, "connect", denied),
        patch.object(socket, "create_connection", denied),
    ):
        yield
