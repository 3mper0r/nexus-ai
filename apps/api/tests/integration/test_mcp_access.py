"""External stdio MCP servers fail closed without a valid user (M5, ADR 0033).

The real ``python -m nexus_api.mcp`` process is started with the database settings and
no, an invalid or an unknown ``NEXUS_MCP_USER``: it must exit with status 2 before it
serves anything (and before it loads the embedding model). A valid user resolves.
"""

from __future__ import annotations

import os
import subprocess
import sys
import uuid

import pytest

from nexus_api.core.config import Settings
from nexus_api.db.engine import create_engine, create_sessionmaker
from nexus_api.mcp.__main__ import McpUserError, resolve_scope
from nexus_api.mcp.client import child_environment
from tests.conftest import TEST_USER_EMAIL, TEST_USER_ID
from tests.integration.conftest import API_ROOT

pytestmark = pytest.mark.integration


def _run_server(settings: Settings, **extra: str) -> subprocess.CompletedProcess[str]:
    env = child_environment(dict(os.environ), settings) | extra
    env.pop("NEXUS_MCP_USER", None)
    env |= extra
    return subprocess.run(
        [sys.executable, "-m", "nexus_api.mcp"],
        cwd=API_ROOT,
        env=env,
        input="",
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


@pytest.mark.parametrize(
    ("user", "message"),
    [
        (None, "NEXUS_MCP_USER is required"),
        ("not an email", "not a valid email"),
        ("nobody-here@example.com", "does not match any NEXUS account"),
    ],
)
def test_external_server_fails_closed(
    migrated_settings: Settings, user: str | None, message: str
) -> None:
    extra = {"NEXUS_MCP_USER": user} if user is not None else {}
    result = _run_server(migrated_settings, **extra)
    assert result.returncode == 2, result.stderr[-500:]
    assert message in result.stderr
    assert result.stdout == "", "nothing may be served on the protocol channel"


async def test_a_valid_user_resolves_case_insensitively(migrated_settings: Settings) -> None:
    engine = create_engine(migrated_settings)
    try:
        sessionmaker = create_sessionmaker(engine)
        settings = migrated_settings.model_copy(
            update={"nexus_mcp_user": f"  {TEST_USER_EMAIL.upper()} "}
        )
        scope = await resolve_scope(settings, sessionmaker)
        assert (scope.mode, scope.user_id) == ("external", TEST_USER_ID)
        delegated = await resolve_scope(
            migrated_settings.model_copy(update={"nexus_mcp_mode": "delegated"}), sessionmaker
        )
        assert (delegated.mode, delegated.user_id) == ("delegated", None)
        with pytest.raises(McpUserError):
            await resolve_scope(
                migrated_settings.model_copy(update={"nexus_mcp_user": f"{uuid.uuid4()}@x.io"}),
                sessionmaker,
            )
    finally:
        await engine.dispose()
