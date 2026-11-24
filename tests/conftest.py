"""Keep tests independent from developer credentials, local .env, and networking."""

import socket
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import patch

import pytest
from sqlalchemy.engine import make_url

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
def no_network(request: pytest.FixtureRequest) -> Iterator[None]:
    integration_url = request.config.getoption("integration_db_url")
    if request.node.get_closest_marker("integration") and integration_url:
        port = make_url(integration_url).port or 5432
        original_connect = socket.socket.connect

        def local_only(sock: socket.socket, address: object) -> None:
            if (
                isinstance(address, tuple)
                and address[0] in ("127.0.0.1", "::1", "localhost")
                and address[1] == port
            ):
                original_connect(sock, address)
                return
            raise AssertionError("Integration tests may connect only to their local database")

        with patch.object(socket.socket, "connect", local_only):
            yield
        return

    def denied(*args: object, **kwargs: object) -> None:
        raise AssertionError("Network access is disabled in unit tests")

    with (
        patch.object(socket.socket, "connect", denied),
        patch.object(socket, "create_connection", denied),
    ):
        yield


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--embedding-cache",
        default=None,
        help="Explicit verified local model cache; never downloads",
    )
    parser.addoption(
        "--integration-db-url",
        dest="integration_db_url",
        default=None,
        help="Explicit disposable loopback PostgreSQL database ending in _test",
    )


def pytest_configure(config: pytest.Config) -> None:
    cache = config.getoption("embedding_cache")
    if cache:
        config.option.embedding_cache = str(Path(cache).resolve())
    value = config.getoption("integration_db_url")
    if value:
        try:
            url = make_url(value)
            if (
                url.drivername not in ("postgresql", "postgresql+psycopg")
                or url.host not in ("127.0.0.1", "localhost", "::1")
                or url.query
                or not url.database
                or not url.database.endswith("_test")
            ):
                raise ValueError
        except Exception:
            raise pytest.UsageError(
                "Integration tests require a loopback PostgreSQL database ending in _test"
            ) from None


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if not config.getoption("embedding_cache"):
        for item in items:
            if item.get_closest_marker("embeddings"):
                item.add_marker(
                    pytest.mark.skip(reason="Supply --embedding-cache for real local model tests")
                )
    if not config.getoption("integration_db_url"):
        for item in items:
            if item.get_closest_marker("integration"):
                item.add_marker(
                    pytest.mark.skip(reason="Supply --integration-db-url for database tests")
                )
