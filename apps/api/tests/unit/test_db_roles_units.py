"""Guards of the database role provisioning (M6 audit F13, ADR 0040). No database."""

from __future__ import annotations

from typing import Any

import pytest

from nexus_api.db import roles


class _NoConnection:
    async def execute(self, *_: Any, **__: Any) -> Any:  # pragma: no cover - never reached
        raise AssertionError("validation must fail before any statement")


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"owner": "Robert'); DROP TABLE x;--"}, "invalid role"),
        ({"database": "nexus; DROP"}, "invalid role or database name"),
        ({"owner_password": "short"}, "at least 16"),
        ({"runtime_password": "same-password-for-both-roles"}, "distinct"),
        ({"runtime": "nexus_owner"}, "distinct"),
    ],
)
async def test_unsafe_role_configuration_is_refused_before_any_statement(
    kwargs: dict[str, Any], message: str
) -> None:
    arguments: dict[str, Any] = {
        "database": "nexus",
        "owner_password": "same-password-for-both-roles",
        "runtime_password": "another-long-password-here",
    } | kwargs
    with pytest.raises(roles.RoleConfigurationError, match=message):
        await roles.provision(_NoConnection(), **arguments)  # type: ignore[arg-type]


def test_passwords_are_quoted_as_literals() -> None:
    assert roles._password_literal("it's a long passphrase") == "'it''s a long passphrase'"


@pytest.mark.parametrize(
    "missing", ["POSTGRES_PASSWORD", "NEXUS_OWNER_PASSWORD", "NEXUS_APP_PASSWORD"]
)
def test_db_init_refuses_missing_credentials(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], missing: str
) -> None:
    env = {
        "POSTGRES_USER": "nexus",
        "POSTGRES_PASSWORD": "admin-password-long-enough",
        "POSTGRES_DB": "nexus",
        "NEXUS_OWNER_PASSWORD": "owner-password-long-enough",
        "NEXUS_APP_PASSWORD": "runtime-password-long-enough",
    }
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv(missing)
    with pytest.raises(SystemExit) as exit_:
        roles.main()
    assert exit_.value.code == 2
    assert f"{missing} is not set" in capsys.readouterr().err


@pytest.mark.parametrize("admin", [roles.OWNER_ROLE, roles.RUNTIME_ROLE])
def test_db_init_refuses_an_application_role_as_administrator(
    monkeypatch: pytest.MonkeyPatch, admin: str
) -> None:
    for key, value in {
        "POSTGRES_USER": admin,
        "POSTGRES_PASSWORD": "admin-password-long-enough",
        "POSTGRES_DB": "nexus",
        "NEXUS_OWNER_PASSWORD": "owner-password-long-enough",
        "NEXUS_APP_PASSWORD": "runtime-password-long-enough",
    }.items():
        monkeypatch.setenv(key, value)
    with pytest.raises(SystemExit) as exit_:
        roles.main()
    assert exit_.value.code == 2
