"""Test runs never migrate a development or production database (fails closed).

A process configured for tests (``APP_ENV=test``: CI, the test suites, a copied CI
step) may only migrate a disposable database: the integration suite's ``<db>_test``
or the browser suite's ``<db>_e2e``. Development (``APP_ENV=local``, ``make migrate``)
and production (the ``migrate`` service) are unaffected.

Regression (2026-12-01): CI's "Apply migrations" step, run locally with the
development ``.env`` loaded and ``APP_ENV=test`` exported, migrated the development
database.
"""

from __future__ import annotations

from nexus_api.core.config import Settings

DISPOSABLE_DATABASE_SUFFIXES = ("_test", "_e2e")


class UnsafeMigrationTargetError(RuntimeError):
    """A test-configured process tried to migrate a non-disposable database."""


def check_migration_target(settings: Settings) -> None:
    """Raise before any connection is made if this migration is not allowed."""
    database = settings.postgres_db
    if settings.app_env == "test" and not database.endswith(DISPOSABLE_DATABASE_SUFFIXES):
        raise UnsafeMigrationTargetError(
            f"refusing to migrate database {database!r} with APP_ENV=test: a test run may "
            f"only migrate a disposable database ({', '.join(DISPOSABLE_DATABASE_SUFFIXES)}"
            " suffix). Migrate the development database with `make migrate`."
        )
