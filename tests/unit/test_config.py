"""Configuration safety boundaries; no real credentials or providers."""

from pathlib import Path

import pytest
from pydantic import ValidationError

from decisionflow.config import Settings


def test_defaults_require_no_credentials() -> None:
    settings = Settings()
    assert settings.llm_mode == "mock"
    assert settings.gemini_api_key is None
    assert settings.external_actions_enabled is False


def test_environment_overrides_dotenv(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    (tmp_path / ".env").write_text("MAX_LLM_CALLS_PER_RUN=5\n", encoding="utf-8")
    monkeypatch.setenv("MAX_LLM_CALLS_PER_RUN", "7")
    assert Settings().max_llm_calls_per_run == 7


@pytest.mark.parametrize("key", [None, "", "   "])
def test_live_mode_requires_nonempty_key(monkeypatch: pytest.MonkeyPatch, key: str | None) -> None:
    monkeypatch.setenv("LLM_MODE", "gemini")
    if key is not None:
        monkeypatch.setenv("GEMINI_API_KEY", key)
    with pytest.raises(ValidationError, match="GEMINI_API_KEY is required"):
        Settings()


def test_secret_is_masked(monkeypatch: pytest.MonkeyPatch) -> None:
    dummy_key = "dummy-test-key-never-a-real-secret"
    monkeypatch.setenv("LLM_MODE", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", dummy_key)
    settings = Settings()
    assert dummy_key not in repr(settings)
    assert dummy_key not in settings.model_dump_json()


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("LLM_MODE", "unknown"),
        ("MAX_LLM_CALLS_PER_RUN", "0"),
        ("MAX_RESEARCH_ROUNDS", "4"),
        ("MAX_REVISION_ROUNDS", "-1"),
        ("GEMINI_REQUESTS_PER_MINUTE", "0"),
        ("LLM_REQUEST_TIMEOUT_SECONDS", "0"),
        ("LLM_REQUEST_TIMEOUT_SECONDS", "nan"),
        ("EXTERNAL_ACTIONS_ENABLED", "true"),
    ],
)
def test_unsafe_configuration_rejected(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    monkeypatch.setenv(name, value)
    with pytest.raises(ValidationError):
        Settings()


def test_validation_error_does_not_display_key(monkeypatch: pytest.MonkeyPatch) -> None:
    dummy_key = "dummy-test-key-never-a-real-secret"
    monkeypatch.setenv("GEMINI_API_KEY", dummy_key)
    monkeypatch.setenv("LLM_MODE", "invalid")
    with pytest.raises(ValidationError) as exc:
        Settings()
    assert dummy_key not in str(exc.value)


def test_example_dotenv_loads_and_external_writes_stay_disabled(tmp_path, monkeypatch):
    root = Path(__file__).resolve().parents[2]
    (tmp_path / ".env").write_text((root / ".env.example").read_text())
    assert Settings().external_actions_enabled is False
    monkeypatch.setenv("EXTERNAL_ACTIONS_ENABLED", "true")
    with pytest.raises(ValidationError):
        Settings()
