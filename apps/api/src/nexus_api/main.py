"""Application factory and process entry point."""

from __future__ import annotations

import asyncio
import os
import signal
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import structlog
import uvicorn
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from nexus_api import __version__
from nexus_api.agent.model import AgentModel, ClaudeAgentModel
from nexus_api.agent.service import AgentService
from nexus_api.agent.tools import TOOL_SCHEMAS, DatabaseToolExecutor, ToolExecutor
from nexus_api.api.v1.router import router as api_v1_router
from nexus_api.auth.service import AuthService
from nexus_api.core.body_limit import BodySizeLimitMiddleware
from nexus_api.core.config import Settings
from nexus_api.core.errors import register_exception_handlers
from nexus_api.core.logging import configure_logging
from nexus_api.core.request_id import REQUEST_ID_HEADER, RequestIdMiddleware
from nexus_api.core.single_process import ProcessLock
from nexus_api.db.engine import create_engine, create_sessionmaker
from nexus_api.db.roles import runtime_role_problems
from nexus_api.documents.ingestion import IngestionRunner
from nexus_api.embeddings.base import Embedder
from nexus_api.embeddings.provider import EmbedderProvider
from nexus_api.extraction import ClaudeExtractor, ExtractionService, Extractor
from nexus_api.llm.claude import ClaudeAnswerGenerator
from nexus_api.llm.generator import AnswerGenerator
from nexus_api.mcp.client import McpToolExecutor
from nexus_api.observability import Tracing
from nexus_api.rag.service import ChatService

# Multipart framing (boundaries, part headers) on top of the file itself.
MULTIPART_OVERHEAD_BYTES = 64 * 1024

logger = structlog.stdlib.get_logger(__name__)


class UnsafeDatabaseRoleError(RuntimeError):
    """The API's database role is more privileged than the runtime role may be."""


def create_app(
    settings: Settings | None = None,
    *,
    embedder: Embedder | None = None,
    answer_generator: AnswerGenerator | None = None,
    agent_model: AgentModel | None = None,
    tool_executor: ToolExecutor | None = None,
    extractor: Extractor | None = None,
    tracing: Tracing | None = None,
) -> FastAPI:
    """Build a fully configured application.

    A factory (instead of a module-level ``app``) means importing this module has
    no side effects, and tests can build isolated apps with explicit settings.
    ``embedder`` injects a ready embedder (tests); by default the pinned
    sentence-transformers model is loaded from the local cache in the background.
    ``answer_generator`` injects a generator (tests); by default Claude is used when
    ``ANTHROPIC_API_KEY`` is set, and grounded answers are disabled otherwise.
    ``agent_model``, ``tool_executor`` and ``extractor`` do the same for agent mode and
    structured extraction (M3). ``tracing`` injects a tracer (tests, with an in-memory
    exporter); by default Langfuse is used only when ``TRACING_ENABLED`` and its keys
    are set (M4).
    """
    if settings is None:
        settings = Settings()  # required values come from env
    configure_logging(settings.log_level, settings.log_format)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine = create_engine(settings)
        # Production: exactly one API process (M6). Fails closed before anything starts.
        # The watchdog re-takes a lock lost with its database session (audit F3) and stops
        # this process gracefully if another process holds it meanwhile.
        process_lock = (
            ProcessLock(engine, on_lost=lambda: os.kill(os.getpid(), signal.SIGTERM))
            if settings.is_production
            else None
        )
        if settings.is_production:
            # Least privilege (ADR 0040): refuse to run with a role that could alter the
            # schema, manage roles or reach server files and programs. Fails closed.
            try:
                async with engine.connect() as conn:
                    problems = await runtime_role_problems(conn)
            except BaseException:
                await engine.dispose()
                raise
            if problems:
                await engine.dispose()
                raise UnsafeDatabaseRoleError(
                    "unsafe database role for the API: " + "; ".join(problems) + " (ADR 0040)"
                )
        if process_lock is not None:
            try:
                await process_lock.acquire()
            except BaseException:
                await engine.dispose()
                raise
            process_lock.start_watchdog()
        app.state.process_lock = process_lock
        app.state.settings = settings
        app.state.engine = engine
        sessionmaker = create_sessionmaker(engine)
        app.state.sessionmaker = sessionmaker
        app.state.auth_service = AuthService(sessionmaker, settings)
        tracer = tracing if tracing is not None else Tracing(settings)
        app.state.tracing = tracer
        if embedder is not None:
            provider = EmbedderProvider.ready(embedder)
        else:
            provider = EmbedderProvider(lambda: _load_default_embedder(settings))
            provider.start_loading()
        runner = IngestionRunner(sessionmaker, provider, settings)
        runner.start()
        generator = answer_generator
        owned_generator: ClaudeAnswerGenerator | None = None
        if generator is None and settings.llm_configured:
            generator = owned_generator = ClaudeAnswerGenerator(settings)
        chat = ChatService(sessionmaker, provider, settings, generator, tracing=tracer)
        chat.start()
        model = agent_model
        owned_agent_model: ClaudeAgentModel | None = None
        if model is None and settings.llm_configured:
            model = owned_agent_model = ClaudeAgentModel(settings, TOOL_SCHEMAS)
        executor: ToolExecutor
        mcp_executor: McpToolExecutor | None = None
        mcp_connect: asyncio.Task[None] | None = None
        if tool_executor is not None:
            executor = tool_executor
        elif settings.agent_tool_backend == "mcp":
            # Our own stdio MCP server as a child process; connecting (and loading its
            # embedding model) runs in the background so startup is not blocked.
            executor = mcp_executor = McpToolExecutor.stdio(settings)
            mcp_connect = asyncio.create_task(mcp_executor.start(), name="mcp-connect")
        else:
            executor = DatabaseToolExecutor(sessionmaker, provider, settings)
        agent = AgentService(
            sessionmaker,
            settings,
            model,
            executor,
            generation_slots=chat.slots,
            background=chat.background,
            ready=lambda: chat.ready,
            tracing=tracer,
        )
        app.state.agent_service = agent
        owned_extractor: ClaudeExtractor | None = None
        if extractor is None and settings.llm_configured:
            owned_extractor = ClaudeExtractor(settings)
        app.state.extraction_service = ExtractionService(
            sessionmaker,
            settings,
            extractor or owned_extractor,
            generation_slots=chat.slots,
            tracing=tracer,
        )
        app.state.embedder_provider = provider
        app.state.ingestion_runner = runner
        app.state.chat_service = chat
        logger.info(
            "application_startup",
            app_env=settings.app_env,
            version=__version__,
            database=settings.database_url.render_as_string(hide_password=True),
            llm_configured=settings.llm_configured,
            llm_model=settings.llm_model,
            tracing=tracer.enabled,
        )
        try:
            yield
        finally:
            # Order matters: stop ingestion (which still writes status updates)
            # before the engine that those writes need is disposed.
            await runner.shutdown()
            await chat.shutdown()
            if owned_generator is not None:
                await owned_generator.aclose()
            if owned_agent_model is not None:
                await owned_agent_model.aclose()
            if mcp_connect is not None and not mcp_connect.done():
                mcp_connect.cancel()
            if mcp_executor is not None:
                await mcp_executor.aclose()
            if owned_extractor is not None:
                await owned_extractor.aclose()
            await provider.shutdown()
            if process_lock is not None:
                await process_lock.release()
            await engine.dispose()
            if tracing is None:  # an injected tracer belongs to the caller
                await tracer.shutdown()
            logger.info("application_shutdown")

    app = FastAPI(
        title="NEXUS AI API",
        version=__version__,
        lifespan=lifespan,
        docs_url=None if settings.is_production else "/docs",
        redoc_url=None,
        openapi_url=None if settings.is_production else "/openapi.json",
    )

    # Middleware added last runs first. CORS is outermost so that even the
    # 500 responses produced by RequestIdMiddleware carry CORS headers.
    # Innermost of ours: runs after the request ID is assigned, so 413s carry it.
    app.add_middleware(
        BodySizeLimitMiddleware,
        max_body_bytes=settings.max_upload_bytes + MULTIPART_OVERHEAD_BYTES,
    )
    app.add_middleware(RequestIdMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type", "Authorization", REQUEST_ID_HEADER],
        expose_headers=[REQUEST_ID_HEADER],
    )

    register_exception_handlers(app)
    app.include_router(api_v1_router)
    return app


def _load_default_embedder(settings: Settings) -> Embedder:
    """Runs in a worker thread (see EmbedderProvider).

    The import lives here, not at module level: importing torch and transformers
    takes seconds of CPU, which would block the event loop (and liveness) if it
    ran in the lifespan, and is unnecessary when an embedder is injected.
    """
    from nexus_api.embeddings.e5 import load_e5_embedder

    return load_e5_embedder(settings)


def run() -> None:
    """Run with uvicorn using settings from the environment (``nexus-api`` script)."""
    settings = Settings()
    uvicorn.run(
        "nexus_api.main:create_app",
        factory=True,
        host=settings.api_host,
        port=settings.api_port,
        log_config=None,
        access_log=False,
    )
