"""Regression tests: the integration suite may only ever DROP/CREATE an isolated
``<db>_test`` database, and never under a production configuration."""

from __future__ import annotations

import os
import subprocess
import sys
from typing import Any

import pytest

from nexus_api.db.migration_guard import UnsafeMigrationTargetError, check_migration_target
from tests.conftest import PRODUCTION, SettingsFactory
from tests.integration.conftest import (
    API_ROOT,
    UnsafeTestDatabaseError,
    resolve_test_database_name,
)


def test_derives_isolated_test_database_name(make_settings: SettingsFactory) -> None:
    name = resolve_test_database_name(make_settings(postgres_db="nexus"))

    assert name == "nexus_test"


def test_refuses_production_configuration(make_settings: SettingsFactory) -> None:
    with pytest.raises(UnsafeTestDatabaseError, match="APP_ENV=production"):
        resolve_test_database_name(make_settings(**PRODUCTION))


@pytest.mark.parametrize(
    "db_name", ['nexus"; DROP DATABASE nexus; --', "Nexus", "1nexus", "x" * 60]
)
def test_refuses_names_unsafe_for_ddl(make_settings: SettingsFactory, db_name: str) -> None:
    with pytest.raises(UnsafeTestDatabaseError, match="unsafe test database name"):
        resolve_test_database_name(make_settings(postgres_db=db_name))


# --- Migrations from a test-configured process (regression, 2026-12-01) ---------------


@pytest.mark.parametrize("db_name", ["nexus_test", "nexus_e2e", "nexus_ci_test"])
def test_test_runs_may_migrate_disposable_databases(
    make_settings: SettingsFactory, db_name: str
) -> None:
    check_migration_target(make_settings(postgres_db=db_name))


@pytest.mark.parametrize("db_name", ["nexus", "nexus_prod", "test_nexus", "nexus_test_backup"])
def test_test_runs_refuse_to_migrate_other_databases(
    make_settings: SettingsFactory, db_name: str
) -> None:
    with pytest.raises(UnsafeMigrationTargetError, match="refusing to migrate"):
        check_migration_target(make_settings(postgres_db=db_name))


@pytest.mark.parametrize("app_env", ["local", "production"])
def test_development_and_production_migrations_are_unaffected(
    make_settings: SettingsFactory, app_env: str
) -> None:
    overrides: dict[str, Any] = dict(PRODUCTION) if app_env == "production" else {}
    check_migration_target(
        make_settings(**{**overrides, "app_env": app_env, "postgres_db": "nexus"})
    )


def test_the_alembic_cli_refuses_before_connecting() -> None:
    """The exact accident: CI's migration step run with APP_ENV=test against the
    development database name. Nothing listens on port 1, so a connection attempt
    would fail differently; the guard must refuse first."""
    env = {
        "PATH": os.environ["PATH"],
        "APP_ENV": "test",
        "LOG_FORMAT": "json",
        "POSTGRES_HOST": "127.0.0.1",
        "POSTGRES_PORT": "1",
        "POSTGRES_USER": "nexus",
        "POSTGRES_PASSWORD": "unit-test-password",
        "POSTGRES_DB": "nexus",
    }
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=API_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode != 0
    assert "refusing to migrate database 'nexus' with APP_ENV=test" in result.stderr
