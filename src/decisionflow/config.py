"""Validated configuration; importing this module performs no external operations."""

from pathlib import Path
from typing import Literal, Self

from pydantic import Field, SecretStr, field_validator, model_validator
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

    database_url: SecretStr = Field(
        default=SecretStr(
            "postgresql://decisionflow_app:decisionflow-app-local-only@127.0.0.1:5432/decisionflow"
        ),
        repr=False,
    )
    database_runtime_password: SecretStr | None = Field(default=None, repr=False)
    database_pool_size: int = Field(default=3, ge=1, le=5)
    database_connect_timeout_seconds: int = Field(default=3, ge=1, le=10)
    database_statement_timeout_ms: int = Field(default=5000, ge=100, le=30000)
    database_readiness_timeout_seconds: float = Field(default=5, gt=0, le=15)
    worker_lease_seconds: int = Field(default=30, ge=6, le=300)
    worker_poll_seconds: float = Field(default=1, ge=0.1, le=30)

    @model_validator(mode="after")
    def validate_database_url(self) -> Self:
        from sqlalchemy.engine import make_url

        try:
            url = make_url(self.database_url.get_secret_value())
            if url.drivername not in ("postgresql", "postgresql+psycopg") or not url.database:
                raise ValueError
        except Exception:
            raise ValueError("DATABASE_URL must be a PostgreSQL connection URL") from None
        return self

    llm_mode: Literal["mock", "gemini"] = "mock"
    gemini_model: str = Field(default="gemini-3.6-flash", min_length=1, max_length=100)
    gemini_api_key: SecretStr | None = Field(default=None, repr=False)
    max_llm_calls_per_run: int = Field(default=12, ge=1, le=100)
    max_research_rounds: int = Field(default=1, ge=0, le=3)
    context_input_target: int = Field(default=12000, ge=1000, le=100000)
    context_window_tokens: int = Field(default=32000, ge=4096, le=200000)
    context_thinking_reserve: int = Field(default=1024, ge=0, le=10000)
    max_revision_rounds: int = Field(default=2, ge=0, le=5)
    gemini_requests_per_minute: int = Field(default=4, ge=1, le=60)
    llm_request_timeout_seconds: float = Field(default=60, gt=0, le=300)
    gemini_input_tokens_per_minute: int = Field(default=20000, ge=1000, le=1000000)
    llm_max_input_tokens_per_run: int = Field(default=60000, ge=1000, le=1000000)
    llm_max_output_tokens: int = Field(default=2500, ge=128, le=4000)
    llm_max_output_tokens_per_run: int = Field(default=30000, ge=128, le=100000)
    llm_active_deadline_seconds: int = Field(default=600, ge=10, le=600)
    llm_max_retries: int = Field(default=2, ge=0, le=2)
    provider_project_label: str = Field(default="default", pattern=r"^[A-Za-z0-9_-]{1,64}$")

    @model_validator(mode="after")
    def allowlisted_model(self) -> Self:
        if self.gemini_model != "gemini-3.6-flash":
            raise ValueError("GEMINI_MODEL must be the verified gemini-3.6-flash model")
        return self

    research_allowed_hosts: tuple[str, ...] = ("en.wikipedia.org",)
    research_curated_urls: tuple[str, ...] = ()
    research_cache_seconds: int = Field(default=3600, ge=0, le=86400)
    research_timeout_seconds: float = Field(default=15, gt=0, le=60)
    research_max_bytes: int = Field(default=1_000_000, ge=1, le=2_000_000)
    research_max_characters: int = Field(default=50_000, ge=1, le=100_000)

    @model_validator(mode="after")
    def validate_research_policy(self) -> Self:
        from decisionflow.research.fetch import FetchPolicy, ResearchFailure

        policy = FetchPolicy(hosts=self.research_allowed_hosts)
        if len(self.research_curated_urls) > 16:
            raise ValueError("At most 16 curated source URLs are supported")
        try:
            for url in self.research_curated_urls:
                policy.canonical(url)
        except ResearchFailure:
            raise ValueError("Curated URL is outside the research allowlist") from None
        return self

    upload_directory: Path = Path("uploads")
    document_max_bytes: int = Field(default=10485760, ge=1, le=10485760)
    document_upload_timeout_seconds: float = Field(default=60, gt=0, le=300)

    document_max_pages: int = Field(default=200, ge=1, le=200)
    document_max_text_characters: int = Field(default=1000000, ge=1, le=1000000)
    document_extraction_timeout_seconds: float = Field(default=20, gt=0, le=60)
    document_extraction_cpu_seconds: int = Field(default=10, ge=1, le=30)
    document_extraction_memory_mb: int = Field(default=512, ge=128, le=1024)

    embedding_cache_directory: Path = Path(".model-cache")
    embedding_threads: int = Field(default=1, ge=1, le=2)
    embedding_batch_size: int = Field(default=8, ge=1, le=16)
    document_chunk_tokens: int = Field(default=200, ge=180, le=220)
    document_chunk_overlap: int = Field(default=30, ge=0, le=100)
    document_max_chunks: int = Field(default=2000, ge=1, le=5000)
    document_index_timeout_seconds: float = Field(default=120, gt=0, le=600)

    knowledge_top_k: int = Field(default=6, ge=1, le=12)
    knowledge_min_score: float = Field(default=0.3, ge=0, le=1, allow_inf_nan=False)
    knowledge_candidate_limit: int = Field(default=128, ge=16, le=256)
    knowledge_timeout_seconds: float = Field(default=15, gt=0, le=60)

    external_actions_enabled: Literal[False] = False

    @field_validator("external_actions_enabled", mode="before")
    @classmethod
    def parse_disabled_actions(cls, value: object) -> object:
        if isinstance(value, str) and value.strip().lower() == "false":
            return False
        return value

    @model_validator(mode="after")
    def require_gemini_key(self) -> Self:
        """Fail early for live mode without revealing the supplied key."""
        if self.llm_mode == "gemini" and (
            self.gemini_api_key is None or not self.gemini_api_key.get_secret_value().strip()
        ):
            raise ValueError("GEMINI_API_KEY is required when LLM_MODE=gemini")
        return self
