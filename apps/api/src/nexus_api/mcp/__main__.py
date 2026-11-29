"""``nexus-mcp`` / ``python -m nexus_api.mcp``: the stdio MCP server (M4, ADR 0026).

stdout carries the MCP protocol, so logs go to stderr. Settings come from the
environment (``uv run --env-file .env nexus-mcp``); the server needs the database and
the local embedding model, never an Anthropic key.
"""

from __future__ import annotations

import asyncio
import sys

from nexus_api.agent.tools import DatabaseToolExecutor
from nexus_api.core.config import Settings
from nexus_api.core.logging import configure_logging
from nexus_api.db.engine import create_engine, create_sessionmaker
from nexus_api.embeddings.provider import EmbedderProvider
from nexus_api.mcp.server import build_server


async def serve(settings: Settings) -> None:
    from nexus_api.embeddings.e5 import load_e5_embedder  # heavy import: only here

    engine = create_engine(settings)
    try:
        # Loaded before serving, so the first search never meets a loading model.
        embedder = await asyncio.to_thread(load_e5_embedder, settings)
        executor = DatabaseToolExecutor(
            create_sessionmaker(engine), EmbedderProvider.ready(embedder), settings
        )
        server = build_server(executor, max_result_chars=settings.mcp_max_result_chars)
        await server.run_stdio_async(show_banner=False)
    finally:
        await engine.dispose()


def main() -> None:
    settings = Settings()
    configure_logging(settings.log_level, settings.log_format, stream=sys.stderr)
    asyncio.run(serve(settings))


if __name__ == "__main__":
    main()
