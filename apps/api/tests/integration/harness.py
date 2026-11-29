"""Shared harness for chat and agent integration tests: a real uvicorn server, SSE
parsing, document ingestion. (httpx's in-process ASGI transport buffers responses.)"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Any

import asyncpg
import httpx
import uvicorn
from fastapi import FastAPI

from nexus_api.core.config import Settings
from nexus_api.main import create_app
from tests.conftest import authenticate_as, wait_until, wait_until_accepting
from tests.fakes import HashEmbedder, make_pdf

Event = tuple[str, dict[str, Any]]
Serve = Callable[..., AbstractAsyncContextManager[tuple[FastAPI, httpx.AsyncClient]]]


async def fetch_value(settings: Settings, query: str, *args: object) -> Any:
    connection = await asyncpg.connect(
        host=settings.postgres_host,
        port=settings.postgres_port,
        user=settings.postgres_user,
        password=settings.postgres_password.get_secret_value(),
        database=settings.postgres_db,
        server_settings={"application_name": "nexus-test-observer"},
    )
    try:
        return await connection.fetchval(query, *args)
    finally:
        await connection.close()


async def clean_chat_tables(settings: Settings) -> None:
    await fetch_value(settings, "TRUNCATE documents, conversations, llm_usage CASCADE")


def make_serve(migrated_settings: Settings) -> Serve:
    """``async with serve(generator, agent_model=..., **settings) as (app, client)``."""

    @asynccontextmanager
    async def factory(
        generator: Any,
        *,
        agent_model: Any = None,
        tool_executor: Any = None,
        extractor: Any = None,
        tracing: Any = None,
        embedder: Any = None,
        principal: Any = None,
        **overrides: Any,
    ) -> AsyncIterator[tuple[FastAPI, httpx.AsyncClient]]:
        unknown = set(overrides) - set(Settings.model_fields)
        assert not unknown, f"not settings: {unknown}"  # catches a missing harness parameter
        settings = migrated_settings.model_copy(update=overrides)
        app = create_app(
            settings,
            embedder=embedder or HashEmbedder(),
            answer_generator=generator,
            agent_model=agent_model,
            tool_executor=tool_executor,
            extractor=extractor,
            tracing=tracing,
        )
        # The fixed test user (or ``principal``); real sign-in is tested separately.
        authenticate_as(app, principal)
        server = uvicorn.Server(
            uvicorn.Config(app, host="127.0.0.1", port=0, log_config=None, lifespan="on")
        )
        task = asyncio.create_task(server.serve())
        try:
            await wait_until(lambda: server.started)
            await wait_until_accepting(app)
            port = server.servers[0].sockets[0].getsockname()[1]
            async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", timeout=20) as client:
                yield app, client
        finally:
            server.should_exit = True
            await task

    return factory


async def ingest_pdf(client: httpx.AsyncClient, *pages: str) -> str:
    data = make_pdf([[line] for line in pages] + [[f"marker{uuid.uuid4().hex[:8]}"]])
    response = await client.post(
        "/api/v1/documents", files={"file": ("handbook.pdf", data, "application/pdf")}
    )
    document_id: str = response.json()["id"]
    async with asyncio.timeout(15):
        # Polling another component's state over HTTP; there is no event to await.
        while (await client.get(f"/api/v1/documents/{document_id}")).json()[  # noqa: ASYNC110
            "status"
        ] != "ready":
            await asyncio.sleep(0.02)
    return document_id


async def new_conversation(client: httpx.AsyncClient) -> str:
    response = await client.post("/api/v1/conversations", json={})
    assert response.status_code == 201
    conversation_id: str = response.json()["id"]
    return conversation_id


def parse_sse(lines: list[str]) -> list[Event]:
    events: list[Event] = []
    name: str = "message"
    data: list[str] = []
    for line in lines:
        if line == "":
            if data:
                events.append((name, json.loads("\n".join(data))))
            name, data = "message", []
        elif line.startswith(":"):
            continue
        else:
            key, _, value = line.partition(":")
            value = value.removeprefix(" ")
            if key == "event":
                name = value
            elif key == "data":
                data.append(value)
    return events


async def ask_sse(
    client: httpx.AsyncClient, conversation_id: str, question: str, **body: Any
) -> tuple[int, list[Event], dict[str, Any] | None]:
    async with client.stream(
        "POST",
        f"/api/v1/conversations/{conversation_id}/messages",
        json={"content": question, **body},
    ) as response:
        if response.headers.get("content-type", "").startswith("application/json"):
            return response.status_code, [], json.loads(await response.aread())
        lines = [line async for line in response.aiter_lines()]
    return response.status_code, parse_sse([*lines, ""]), None


async def get_messages(client: httpx.AsyncClient, conversation_id: str) -> list[dict[str, Any]]:
    detail = (await client.get(f"/api/v1/conversations/{conversation_id}")).json()
    messages: list[dict[str, Any]] = detail["messages"]
    return messages
