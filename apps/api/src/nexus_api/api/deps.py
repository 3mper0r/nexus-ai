"""FastAPI dependencies that expose lifespan-managed resources to handlers.

Resources live on ``app.state`` (set in the lifespan). These accessors give
handlers typed access and are the seam tests use via ``dependency_overrides``.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from nexus_api.agent.service import AgentService
from nexus_api.auth.service import AuthService
from nexus_api.auth.session import Principal, authenticate
from nexus_api.core.config import Settings
from nexus_api.documents.ingestion import IngestionRunner
from nexus_api.embeddings.provider import EmbedderProvider
from nexus_api.extraction import ExtractionService
from nexus_api.observability import DISABLED, Tracing
from nexus_api.rag.service import ChatService


def get_settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


def get_engine(request: Request) -> AsyncEngine:
    engine: AsyncEngine = request.app.state.engine
    return engine


async def get_db_session(request: Request) -> AsyncIterator[AsyncSession]:
    """One session per request; closed (and rolled back if uncommitted) on exit.

    The ``async with`` must live directly in this generator. Delegating to another
    async generator via ``async for ... yield`` would leave the inner generator
    suspended when the endpoint raises, leaking its connection until GC.
    """
    sessionmaker: async_sessionmaker[AsyncSession] = request.app.state.sessionmaker
    async with sessionmaker() as session:
        yield session


def get_embedder_provider(request: Request) -> EmbedderProvider:
    provider: EmbedderProvider = request.app.state.embedder_provider
    return provider


def get_ingestion_runner(request: Request) -> IngestionRunner:
    runner: IngestionRunner = request.app.state.ingestion_runner
    return runner


def get_chat_service(request: Request) -> ChatService:
    chat: ChatService = request.app.state.chat_service
    return chat


def get_agent_service(request: Request) -> AgentService:
    agent: AgentService = request.app.state.agent_service
    return agent


def get_extraction_service(request: Request) -> ExtractionService:
    extraction: ExtractionService = request.app.state.extraction_service
    return extraction


def get_auth_service(request: Request) -> AuthService:
    auth: AuthService = request.app.state.auth_service
    return auth


async def require_user(request: Request) -> Principal:
    """The validated session's principal (401/403 otherwise).

    FastAPI evaluates a dependency once per request, so the router-level guard and a
    handler parameter share one lookup. Nothing is cached on ``request.state``: some
    ASGI stacks share that dict between requests, and a cached principal outlived its
    revoked session (M5 audit finding).
    """
    return await authenticate(request, request.app.state.sessionmaker, request.app.state.settings)


def get_tracing(request: Request) -> Tracing:
    tracing: Tracing = getattr(request.app.state, "tracing", DISABLED)
    return tracing


SettingsDep = Annotated[Settings, Depends(get_settings)]
EngineDep = Annotated[AsyncEngine, Depends(get_engine)]
DbSessionDep = Annotated[AsyncSession, Depends(get_db_session)]
EmbedderProviderDep = Annotated[EmbedderProvider, Depends(get_embedder_provider)]
IngestionRunnerDep = Annotated[IngestionRunner, Depends(get_ingestion_runner)]
ChatServiceDep = Annotated[ChatService, Depends(get_chat_service)]
AgentServiceDep = Annotated[AgentService, Depends(get_agent_service)]
ExtractionServiceDep = Annotated[ExtractionService, Depends(get_extraction_service)]
TracingDep = Annotated[Tracing, Depends(get_tracing)]
AuthServiceDep = Annotated[AuthService, Depends(get_auth_service)]
CurrentUserDep = Annotated[Principal, Depends(require_user)]
