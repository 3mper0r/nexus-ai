"""``nexus-mcp`` / ``python -m nexus_api.mcp``: the stdio MCP server (M4, ADR 0026).

stdout carries the MCP protocol, so logs go to stderr. Settings come from the
environment (``uv run --env-file .env nexus-mcp``); the server needs the database and
the local embedding model, never an Anthropic key.

Access (M5, ADR 0033): an external client's server acts as ``NEXUS_MCP_USER``. A
missing, malformed or unknown user **fails closed**: the process exits with status 2
before it serves anything. ``NEXUS_MCP_MODE=delegated`` is set only by the API for its
own child, which then takes the owner per call from trusted context.
"""

from __future__ import annotations

import asyncio
import sys

from nexus_api.agent.tools import DatabaseToolExecutor
from nexus_api.auth import repository as auth_repository
from nexus_api.auth.emails import InvalidEmailError, normalise_email
from nexus_api.core.config import Settings
from nexus_api.core.logging import configure_logging
from nexus_api.db.engine import create_engine, create_sessionmaker
from nexus_api.embeddings.provider import EmbedderProvider
from nexus_api.mcp.server import McpScope, build_server


class McpUserError(SystemExit):
    """Startup refused: the external server has no valid user (exit status 2)."""

    def __init__(self, message: str) -> None:
        print(f"nexus-mcp: {message}", file=sys.stderr)
        super().__init__(2)


async def resolve_scope(settings: Settings, sessionmaker: object) -> McpScope:
    if settings.nexus_mcp_mode == "delegated":
        return McpScope.delegated()
    if not (settings.nexus_mcp_user or "").strip():
        raise McpUserError("NEXUS_MCP_USER is required: the email of the NEXUS user to act as.")
    try:
        email = normalise_email(settings.nexus_mcp_user or "")
    except InvalidEmailError:
        raise McpUserError("NEXUS_MCP_USER is not a valid email address.") from None
    user = await auth_repository.get_user_by_email(sessionmaker, email)  # type: ignore[arg-type]
    if user is None:
        raise McpUserError("NEXUS_MCP_USER does not match any NEXUS account.")
    return McpScope.external(user.id)


async def serve(settings: Settings) -> None:
    from nexus_api.embeddings.e5 import load_e5_embedder  # heavy import: only here

    engine = create_engine(settings)
    try:
        sessionmaker = create_sessionmaker(engine)
        scope = await resolve_scope(settings, sessionmaker)  # fail closed, before the model
        # Loaded before serving, so the first search never meets a loading model.
        embedder = await asyncio.to_thread(load_e5_embedder, settings)
        executor = DatabaseToolExecutor(sessionmaker, EmbedderProvider.ready(embedder), settings)
        server = build_server(executor, max_result_chars=settings.mcp_max_result_chars, scope=scope)
        await server.run_stdio_async(show_banner=False)
    finally:
        await engine.dispose()


def main() -> None:
    settings = Settings()
    configure_logging(settings.log_level, settings.log_format, stream=sys.stderr)
    asyncio.run(serve(settings))


if __name__ == "__main__":
    main()
