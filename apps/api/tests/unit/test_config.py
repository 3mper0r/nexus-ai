from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import SecretStr, ValidationError

from nexus_api.core.config import Settings
from tests.conftest import PRODUCTION, SettingsFactory


def test_defaults_are_local_development_values(make_settings: SettingsFactory) -> None:
    settings = make_settings(app_env="local", postgres_port=5434)

    assert settings.app_env == "local"
    assert settings.api_port == 8000
    assert settings.postgres_port == 5434
    assert settings.cors_origins == ["http://localhost:3000"]


def test_password_is_required() -> None:
    with pytest.raises(ValidationError, match="postgres_password"):
        Settings(_env_file=None)


def test_reads_values_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_PASSWORD", "from-env")
    monkeypatch.setenv("API_PORT", "9001")
    monkeypatch.setenv("CORS_ORIGINS", "http://localhost:3000, https://nexus.example.com")

    settings = Settings()

    assert settings.postgres_password.get_secret_value() == "from-env"
    assert settings.api_port == 9001
    assert settings.cors_origins == ["http://localhost:3000", "https://nexus.example.com"]


@pytest.mark.parametrize(
    "origins",
    ["*", "localhost:3000", "http://localhost:3000/app", "ftp://example.com"],
)
def test_rejects_invalid_cors_origins(make_settings: SettingsFactory, origins: str) -> None:
    with pytest.raises(ValidationError, match="cors_origins"):
        make_settings(cors_origins=origins)


@pytest.mark.parametrize("port", [0, 70000])
def test_rejects_out_of_range_ports(make_settings: SettingsFactory, port: int) -> None:
    with pytest.raises(ValidationError, match="api_port"):
        make_settings(api_port=port)


def test_rejects_unknown_environment(make_settings: SettingsFactory) -> None:
    with pytest.raises(ValidationError, match="app_env"):
        make_settings(app_env="staging")


def test_rejects_non_positive_health_timeout(make_settings: SettingsFactory) -> None:
    with pytest.raises(ValidationError, match="db_health_timeout_seconds"):
        make_settings(db_health_timeout_seconds=0)


def test_production_requires_json_logs(make_settings: SettingsFactory) -> None:
    with pytest.raises(ValidationError, match="LOG_FORMAT must be 'json'"):
        make_settings(**PRODUCTION | {"log_format": "console"})


def test_database_url_escapes_and_masks_password(make_settings: SettingsFactory) -> None:
    settings = make_settings(postgres_password="p@ss/word:1", postgres_port=5434)
    url = settings.database_url

    assert url.drivername == "postgresql+asyncpg"
    assert url.password == "p@ss/word:1"
    assert "p@ss" not in str(url)
    assert "p@ss" not in repr(settings)
    assert url.render_as_string(hide_password=False).startswith(
        "postgresql+asyncpg://nexus:p%40ss%2Fword%3A1@127.0.0.1:5434/"
    )


# --- M1: ingestion, embedding and search settings ---------------------------------


def test_m1_defaults(make_settings: SettingsFactory) -> None:
    settings = make_settings()

    assert settings.embedding_model_name == "intfloat/multilingual-e5-small"
    assert len(settings.embedding_model_revision) == 40
    assert settings.max_upload_bytes == 20 * 1024 * 1024
    assert settings.chunk_tokens == 400
    assert settings.ingest_max_concurrency == 1


@pytest.mark.parametrize("revision", ["main", "v1.0", "614241f", "Z" * 40])
def test_model_revision_must_be_a_commit_hash(
    make_settings: SettingsFactory, revision: str
) -> None:
    with pytest.raises(ValidationError, match="commit hash"):
        make_settings(embedding_model_revision=revision)


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"chunk_tokens": 500}, "CHUNK_TOKENS must be <= 496"),
        ({"chunk_tokens": 100, "chunk_overlap_tokens": 50}, "less than half"),
        ({"search_top_k_max": 50, "search_ef_search": 40}, "SEARCH_EF_SEARCH"),
        ({"max_page_chars": 10}, "max_page_chars"),
        ({"max_document_chars": 10}, "max_document_chars"),
    ],
)
def test_rejects_inconsistent_m1_settings(
    make_settings: SettingsFactory, overrides: dict[str, object], message: str
) -> None:
    with pytest.raises(ValidationError, match=message):
        make_settings(**overrides)


def test_trusted_proxies_parse_as_a_plain_comma_separated_list(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Regression (CI #7): pydantic-settings decoded list fields as JSON, so the value
    from .env.example ("127.0.0.1,::1") stopped the e2e API from starting in CI."""
    monkeypatch.setenv("TRUSTED_PROXY_IPS", "127.0.0.1,::1, 172.30.0.10/32")
    settings = Settings(postgres_password=SecretStr("x" * 20))
    assert settings.trusted_proxy_ips == ["127.0.0.1", "::1", "172.30.0.10/32"]
    monkeypatch.setenv("TRUSTED_PROXY_IPS", "not-an-ip")
    with pytest.raises(ValidationError, match="TRUSTED_PROXY_IPS"):
        Settings(postgres_password=SecretStr("x" * 20))


def test_the_env_template_loads(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every value in .env.example must be accepted by Settings (CI copies it)."""
    template = Path(__file__).resolve().parents[4] / ".env.example"
    for line in template.read_text().splitlines():
        if line and not line.startswith("#") and "=" in line:
            key, _, value = line.partition("=")
            monkeypatch.setenv(key.strip(), value.strip())
    Settings()
