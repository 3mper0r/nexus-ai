"""Production fails closed on unsafe configuration (M6, ADR 0037, amendment A.7)."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from tests.conftest import PRODUCTION, SettingsFactory


def test_the_reference_production_configuration_is_accepted(
    make_settings: SettingsFactory,
) -> None:
    settings = make_settings(**PRODUCTION)
    assert settings.is_production


@pytest.mark.parametrize(
    ("override", "message"),
    [
        ({"postgres_password": "change-me-please-now"}, "POSTGRES_PASSWORD is a placeholder"),
        ({"postgres_password": "short-but-ok"}, "POSTGRES_PASSWORD is a placeholder"),
        ({"postgres_password": "nexus-ci-only"}, "POSTGRES_PASSWORD is a placeholder"),
        ({"anthropic_api_key": "sk-ant-example-placeholder"}, "ANTHROPIC_API_KEY is a placeholder"),
        ({"cors_origins": "http://nexus.example.org"}, "CORS_ORIGINS must list https://"),
        ({"trusted_proxy_ips": "0.0.0.0/0"}, "TRUSTED_PROXY_IPS must be private"),
        ({"trusted_proxy_ips": "10.0.0.0/8"}, "TRUSTED_PROXY_IPS must be private"),
        ({"trusted_proxy_ips": "8.8.8.8"}, "TRUSTED_PROXY_IPS must be private"),
        ({"trusted_proxy_ips": ""}, "TRUSTED_PROXY_IPS must name"),
        ({"registration_enabled": None}, "REGISTRATION_ENABLED must be set explicitly"),
        ({"trace_content": True}, "TRACE_CONTENT must be false"),
        ({"user_daily_budget_usd": 0}, "must be positive"),
        ({"web_concurrency": 2}, "WEB_CONCURRENCY must be 1"),
        ({"log_format": "console"}, "LOG_FORMAT must be 'json'"),
    ],
)
def test_unsafe_production_settings_are_refused(
    make_settings: SettingsFactory, override: dict[str, Any], message: str
) -> None:
    with pytest.raises(ValidationError, match=message) as caught:
        make_settings(**PRODUCTION | override)
    rendered = str(caught.value)
    for value in override.values():
        if isinstance(value, str) and len(value) >= 8:
            assert value not in rendered, "a validation error must never echo a value"


def test_errors_never_echo_the_database_password(make_settings: SettingsFactory) -> None:
    secret = "Zq-real-looking-secret-but-placeholder-change-me"
    with pytest.raises(ValidationError) as caught:
        make_settings(**PRODUCTION | {"postgres_password": secret})
    assert secret not in str(caught.value)
    assert "input_value" not in str(caught.value)


def test_development_keeps_its_relaxed_defaults(make_settings: SettingsFactory) -> None:
    settings = make_settings(postgres_password="dev", cors_origins="http://localhost:3000")
    assert not settings.is_production
    assert settings.registration_open


def test_one_worker_is_fine(make_settings: SettingsFactory) -> None:
    assert make_settings(**PRODUCTION | {"web_concurrency": 1}).web_concurrency == 1
