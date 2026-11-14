"""Validated configuration; importing this module performs no external operations."""

from typing import Literal, Self

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Load settings from environment variables and an optional local .env file.

    Never log the full settings model or validation error inputs. SecretStr masks
    normal representations; it is not an access-control boundary.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        hide_input_in_errors=True,
        frozen=True,
    )

    operator_api_token: SecretStr | None = Field(default=None, repr=False)

    llm_mode: Literal["mock", "gemini"] = "mock"
    gemini_model: str = Field(default="gemini-3.6-flash", min_length=1, max_length=100)
    gemini_api_key: SecretStr | None = Field(default=None, repr=False)
    max_llm_calls_per_run: int = Field(default=12, ge=1, le=100)
    max_research_rounds: int = Field(default=1, ge=0, le=3)
    max_revision_rounds: int = Field(default=2, ge=0, le=5)
    gemini_requests_per_minute: int = Field(default=4, ge=1, le=60)
    llm_request_timeout_seconds: float = Field(default=60, gt=0, le=300)
    external_actions_enabled: Literal[False] = False

    @model_validator(mode="after")
    def require_gemini_key(self) -> Self:
        """Fail early for live mode without revealing the supplied key."""
        if self.llm_mode == "gemini" and (
            self.gemini_api_key is None or not self.gemini_api_key.get_secret_value().strip()
        ):
            raise ValueError("GEMINI_API_KEY is required when LLM_MODE=gemini")
        return self
