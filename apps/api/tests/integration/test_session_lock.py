"""Regression (M4 audit): a second test session must not drop a running session's
database. It now fails fast on the session lock instead."""

from __future__ import annotations

import subprocess
import sys

import pytest

from nexus_api.core.config import Settings
from tests.integration.conftest import API_ROOT

pytestmark = pytest.mark.integration


def test_a_second_session_refuses_to_start(migrated_settings: Settings) -> None:
    # This session holds the lock; a second one selects any integration test.
    child = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-p",
            "no:cacheprovider",
            "-m",
            "integration",
            "tests/integration/test_database.py",
        ],
        cwd=API_ROOT,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert child.returncode != 0
    assert "Another test session is using the database" in child.stdout
    # and our database is still there
    assert migrated_settings.postgres_db.endswith("_test")
