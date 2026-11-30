"""Application configuration loaded from environment variables.

Configuration is read exclusively from the process environment (12-factor). The
developer workflow injects the repository-root ``.env`` file via
``uv run --env-file`` (see the Makefile), so application code never needs to know
where an env file lives on disk.
"""

from __future__ import annotations

import ipaddress
import re
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict
from sqlalchemy.engine import URL

AppEnv = Literal["local", "test", "production"]
LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]
LogFormat = Literal["console", "json"]
LlmEffort = Literal["low", "medium", "high", "xhigh", "max"]

# The embedding model accepts at most 512 tokens. A chunk is embedded as
# "passage: " + text plus <s> and </s>, so chunks must leave room for those.
EMBEDDING_MODEL_MAX_TOKENS = 512
EMBEDDING_RESERVED_TOKENS = 16
_COMMIT_HASH = re.compile(r"^[0-9a-f]{40}$")


_PLACEHOLDER_SECRETS = ("change-me", "changeme", "example", "placeholder", "password", "secret")
_KNOWN_WEAK = {"postgres", "nexus", "nexus-ci-only", "admin", "root"}


def production_problems(settings: Settings) -> list[str]:
    """Why ``settings`` is unsafe for production (fail closed, M6 amendment A.7)."""
    problems: list[str] = []
    if settings.log_format != "json":
        problems.append("LOG_FORMAT must be 'json'")
    password = settings.postgres_password.get_secret_value()
    lowered = password.lower()
    if (
        len(password) < 16
        or lowered in _KNOWN_WEAK
        or any(marker in lowered for marker in _PLACEHOLDER_SECRETS)
    ):
        problems.append("POSTGRES_PASSWORD is a placeholder or shorter than 16 characters")
    key = settings.anthropic_api_key.get_secret_value() if settings.anthropic_api_key else ""
    if key and any(marker in key.lower() for marker in _PLACEHOLDER_SECRETS):
        problems.append("ANTHROPIC_API_KEY is a placeholder (leave it empty to disable answers)")
    if any(not origin.startswith("https://") for origin in settings.cors_origins):
        problems.append("CORS_ORIGINS must list https:// origins only")
    if not settings.trusted_proxy_ips:
        problems.append("TRUSTED_PROXY_IPS must name the web server's address")
    for entry in settings.trusted_proxy_ips:
        network = ipaddress.ip_network(entry, strict=False)
        too_wide = network.prefixlen < (24 if network.version == 4 else 64)
        if too_wide or not (network.is_private or network.is_loopback):
            problems.append(
                "TRUSTED_PROXY_IPS must be private addresses or narrow ranges "
                "(at most /24 for IPv4, /64 for IPv6) of the web server"
            )
            break
    if settings.registration_enabled is None:
        problems.append("REGISTRATION_ENABLED must be set explicitly (true or false)")
    if settings.trace_content:
        problems.append("TRACE_CONTENT must be false")
    if settings.llm_daily_budget_usd <= 0 or settings.user_daily_budget_usd <= 0:
        problems.append("LLM_DAILY_BUDGET_USD and USER_DAILY_BUDGET_USD must be positive")
    if settings.web_concurrency is not None and settings.web_concurrency > 1:
        problems.append("WEB_CONCURRENCY must be 1: exactly one API process is supported")
    return problems


class Settings(BaseSettings):
    """Validated, immutable application settings."""

    model_config = SettingsConfigDict(
        env_file=None,
        case_sensitive=False,
        extra="ignore",
        frozen=True,
        # M6: an empty variable means "unset" (REGISTRATION_ENABLED= was a parse error),
        # and validation errors never echo their input: the raw environment holds
        # secrets (POSTGRES_PASSWORD, ANTHROPIC_API_KEY) and startup errors reach logs.
        env_ignore_empty=True,
        hide_input_in_errors=True,
    )

    # --- Application ---------------------------------------------------------
    app_env: AppEnv = "local"
    log_level: LogLevel = "INFO"
    log_format: LogFormat = "console"
    api_host: str = "127.0.0.1"
    api_port: int = Field(default=8000, ge=1, le=65535)
    cors_origins: Annotated[list[str], NoDecode] = ["http://localhost:3000"]

    # --- Database ------------------------------------------------------------
    postgres_host: str = "127.0.0.1"
    postgres_port: int = Field(default=5434, ge=1, le=65535)
    postgres_user: str = Field(default="nexus", min_length=1)
    postgres_password: SecretStr
    postgres_db: str = Field(default="nexus", min_length=1)
    db_pool_size: int = Field(default=5, ge=1, le=50)
    db_max_overflow: int = Field(default=5, ge=0, le=50)
    db_connect_timeout_seconds: float = Field(default=5.0, gt=0, le=60)
    db_health_timeout_seconds: float = Field(default=2.0, gt=0, le=30)

    # --- Uploads -------------------------------------------------------------
    max_upload_bytes: int = Field(default=20 * 1024 * 1024, ge=1024, le=200 * 1024 * 1024)
    max_pdf_pages: int = Field(default=500, ge=1, le=5000)
    # Extracted-text caps. A small, highly compressed PDF can expand to millions of
    # characters per page (pypdf only caps each stream at 75 MB); without these
    # limits one upload could exhaust memory and occupy ingestion for days.
    # A dense printed page holds ~3,000-6,000 characters.
    max_page_chars: int = Field(default=100_000, ge=1_000, le=10_000_000)
    max_document_chars: int = Field(default=5_000_000, ge=10_000, le=100_000_000)

    # --- Embeddings ----------------------------------------------------------
    embedding_model_name: str = Field(default="intfloat/multilingual-e5-small", min_length=1)
    # A commit hash, never a branch: model repositories are mutable.
    embedding_model_revision: str = "614241f622f53c4eeff9890bdc4f31cfecc418b3"
    # None means the Hugging Face default cache (~/.cache/huggingface/hub).
    embedding_cache_dir: Path | None = None
    embedding_batch_size: int = Field(default=16, ge=1, le=256)
    embedding_threads: int = Field(default=4, ge=1, le=64)

    # --- Chunking --------------------------------------------------------------
    chunk_tokens: int = Field(default=400, ge=32)
    chunk_overlap_tokens: int = Field(default=60, ge=0)

    # --- Ingestion queue -------------------------------------------------------
    ingest_max_concurrency: int = Field(default=1, ge=1, le=8)
    # Accepted but unfinished documents (queued + running). Bounds memory at
    # roughly max_upload_bytes * ingest_queue_capacity.
    ingest_queue_capacity: int = Field(default=8, ge=1, le=100)

    # --- Search ------------------------------------------------------------------
    search_top_k_max: int = Field(default=20, ge=1, le=100)
    search_ef_search: int = Field(default=64, ge=1, le=1000)

    # --- Grounded answers (Claude) ----------------------------------------------
    # Optional: without a key, search keeps working and /chat explains the setup.
    anthropic_api_key: SecretStr | None = None
    llm_model: str = "claude-sonnet-5-5"
    llm_effort: LlmEffort = "low"
    llm_max_output_tokens: int = Field(default=2048, ge=256, le=64_000)
    llm_daily_budget_usd: float = Field(default=1.0, ge=0, le=1000)
    llm_max_concurrent_generations: int = Field(default=4, ge=1, le=32)
    llm_timeout_seconds: float = Field(default=120.0, gt=0, le=600)
    llm_max_retries: int = Field(default=2, ge=0, le=5)

    # --- Retrieval-augmented generation -------------------------------------------
    rag_top_k: int = Field(default=8, ge=1, le=20)
    rag_context_char_budget: int = Field(default=24_000, ge=1_000, le=200_000)
    rag_history_turns: int = Field(default=4, ge=0, le=20)

    # --- Agent mode (M3, ADR 0023): hard limits per run, enforced before every step.
    agent_effort: LlmEffort = "medium"
    agent_max_model_calls: int = Field(default=6, ge=1, le=20)
    agent_max_tool_calls: int = Field(default=10, ge=0, le=50)
    agent_max_parallel_tools: int = Field(default=3, ge=1, le=10)
    agent_timeout_seconds: float = Field(default=120.0, gt=0, le=600)
    agent_run_budget_usd: float = Field(default=0.15, gt=0, le=100)
    agent_max_concurrent_runs: int = Field(default=2, ge=1, le=16)
    agent_max_tool_result_chars: int = Field(default=40_000, ge=1_000, le=400_000)
    agent_tool_timeout_seconds: float = Field(default=10.0, gt=0, le=120)
    agent_max_output_tokens: int = Field(default=2048, ge=256, le=64_000)

    # Where the agent's tools run (M4, ADR 0027): in-process (default), or through our
    # own MCP server over stdio (same validation and limits, proves interoperability).
    agent_tool_backend: Literal["direct", "mcp"] = "direct"
    mcp_max_result_chars: int = Field(default=12_000, ge=1_000, le=100_000)
    mcp_call_timeout_seconds: float = Field(default=15.0, gt=0, le=120)

    # --- Tracing (M4, ADR 0028): off by default, metadata only, never fatal.
    tracing_enabled: bool = False
    langfuse_public_key: str | None = None
    langfuse_secret_key: SecretStr | None = None
    langfuse_base_url: str = "http://127.0.0.1:3100"
    tracing_sample_rate: float = Field(default=1.0, ge=0, le=1)
    # Question, passage and answer text in traces: local development only.
    trace_content: bool = False

    # --- Evaluation (M4, ADR 0030): hard cap per evaluation run.
    eval_budget_usd: float = Field(default=0.50, gt=0, le=10)

    # --- Accounts and sessions (M5, ADR 0031)
    session_ttl_days: int = Field(default=7, ge=1, le=90)  # sliding
    session_absolute_days: int = Field(default=30, ge=1, le=365)
    # None: open sign-up except in production.
    registration_enabled: bool | None = None
    # Owner of the data that existed before accounts (migration 0007); no credentials.
    bootstrap_owner_email: str = "owner@localhost"
    # Per-user daily cap (M5, ADR 0032), inside the global LLM_DAILY_BUDGET_USD.
    user_daily_budget_usd: float = Field(default=0.50, ge=0, le=1000)
    # TCP peers allowed to state the client IP (X-Nexus-Client-IP): our Next.js server.
    # Addresses or CIDR ranges, comma-separated. NoDecode: the environment value is a
    # plain list, not JSON (CI regression: "127.0.0.1,::1" failed to parse).
    trusted_proxy_ips: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["127.0.0.1", "::1"]
    )
    login_max_failures_per_account: int = Field(default=5, ge=1, le=100)
    login_max_failures_per_ip: int = Field(default=50, ge=1, le=10_000)
    login_window_seconds: int = Field(default=900, ge=10, le=86_400)
    login_throttle_max_keys: int = Field(default=10_000, ge=100, le=1_000_000)
    password_hash_concurrency: int = Field(default=4, ge=1, le=64)
    # External stdio MCP clients act as exactly this user (M5, ADR 0033); required.
    nexus_mcp_user: str | None = None
    # Set only by the API for its own child (delegated: owner per call in _meta).
    nexus_mcp_mode: Literal["external", "delegated"] = "external"

    # --- Deployment (M6, ADR 0037) -----------------------------------------------------
    # uvicorn reads WEB_CONCURRENCY as its worker count; only one process is supported.
    web_concurrency: int | None = Field(default=None, ge=0)

    # --- Structured extraction (M3, ADR 0025)
    extract_context_char_budget: int = Field(default=24_000, ge=1_000, le=200_000)
    extract_max_output_tokens: int = Field(default=2048, ge=256, le=16_000)

    @field_validator("cors_origins", mode="before")
    @classmethod
    def _split_cors_origins(cls, value: object) -> object:
        """Accept a comma-separated string from the environment."""
        if isinstance(value, str):
            return [item.strip() for item in value.split(",") if item.strip()]
        return value

    @field_validator("cors_origins")
    @classmethod
    def _validate_cors_origins(cls, origins: list[str]) -> list[str]:
        for origin in origins:
            if origin == "*":
                raise ValueError("wildcard CORS origin is not allowed; list origins explicitly")
            parts = urlsplit(origin)
            if parts.scheme not in {"http", "https"} or not parts.netloc:
                raise ValueError(f"invalid CORS origin {origin!r}: expected scheme://host[:port]")
            if parts.path or parts.query or parts.fragment:
                raise ValueError(f"invalid CORS origin {origin!r}: must not contain a path")
        return origins

    @field_validator("trusted_proxy_ips", mode="before")
    @classmethod
    def _split_proxies(cls, value: object) -> object:
        if isinstance(value, str):
            return [item.strip() for item in value.split(",") if item.strip()]
        return value

    @field_validator("trusted_proxy_ips")
    @classmethod
    def _validate_proxies(cls, entries: list[str]) -> list[str]:
        for entry in entries:
            try:
                ipaddress.ip_network(entry, strict=False)
            except ValueError:
                raise ValueError(
                    f"TRUSTED_PROXY_IPS entry {entry!r} is not an IP address or CIDR range"
                ) from None
        return entries

    @field_validator("embedding_model_revision")
    @classmethod
    def _validate_revision(cls, revision: str) -> str:
        if not _COMMIT_HASH.fullmatch(revision):
            raise ValueError("EMBEDDING_MODEL_REVISION must be a 40-character commit hash")
        return revision

    @model_validator(mode="after")
    def _validate_production(self) -> Settings:
        if self.app_env == "production":
            problems = production_problems(self)
            if problems:
                # Names only, never values: secrets must not reach logs (M6, amendment A.7).
                raise ValueError("unsafe production configuration: " + "; ".join(problems))
        if self.session_absolute_days < self.session_ttl_days:
            raise ValueError("SESSION_ABSOLUTE_DAYS must be >= SESSION_TTL_DAYS")
        return self

    @model_validator(mode="after")
    def _validate_chunking(self) -> Settings:
        limit = EMBEDDING_MODEL_MAX_TOKENS - EMBEDDING_RESERVED_TOKENS
        if self.chunk_tokens > limit:
            raise ValueError(f"CHUNK_TOKENS must be <= {limit} (model limit minus prefix)")
        if self.chunk_overlap_tokens >= self.chunk_tokens // 2:
            raise ValueError("CHUNK_OVERLAP_TOKENS must be less than half of CHUNK_TOKENS")
        if self.search_top_k_max > self.search_ef_search:
            raise ValueError("SEARCH_EF_SEARCH must be >= SEARCH_TOP_K_MAX")
        if self.rag_top_k > self.search_top_k_max:
            raise ValueError("RAG_TOP_K must be <= SEARCH_TOP_K_MAX")
        return self

    @model_validator(mode="after")
    def _validate_llm_model(self) -> Settings:
        # Imported here: pricing is a leaf module, config must not import app code at load.
        from nexus_api.llm.pricing import PRICES

        if self.llm_model not in PRICES:
            known = ", ".join(sorted(PRICES))
            raise ValueError(
                f"LLM_MODEL {self.llm_model!r} has no price entry (known: {known}); "
                "budget enforcement needs one"
            )
        return self

    @property
    def llm_configured(self) -> bool:
        key = self.anthropic_api_key
        return key is not None and bool(key.get_secret_value().strip())

    @property
    def tracing_configured(self) -> bool:
        """Tracing is on only when enabled *and* both Langfuse keys are present."""
        secret = self.langfuse_secret_key
        return (
            self.tracing_enabled
            and bool((self.langfuse_public_key or "").strip())
            and secret is not None
            and bool(secret.get_secret_value().strip())
        )

    @property
    def database_url(self) -> URL:
        """SQLAlchemy URL for the asyncpg driver.

        ``URL`` escapes special characters in credentials and masks the password in
        its ``repr``/``str``, so it is safe to log accidentally.
        """
        return URL.create(
            drivername="postgresql+asyncpg",
            username=self.postgres_user,
            password=self.postgres_password.get_secret_value(),
            host=self.postgres_host,
            port=self.postgres_port,
            database=self.postgres_db,
        )

    @property
    def is_production(self) -> bool:
        return self.app_env == "production"

    @property
    def registration_open(self) -> bool:
        if self.registration_enabled is None:
            return not self.is_production
        return self.registration_enabled
