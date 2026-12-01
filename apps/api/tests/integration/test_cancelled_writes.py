"""Writes made while a request is being cancelled land before the run is reported over.

Regression (post-M6 CI flake): under the SSE response's anyio cancel scope, ``await
asyncio.shield(write)`` returns at once and leaves the write running detached. The
generation slot was then released (and shutdown could dispose the engine) before the
cancelled outcome was stored: a client saw a free slot and read a ``streaming`` row or
a run without its cancelled step, and shutdown leaked the write's connection. The
writes here are slowed down so that the race is lost every time, not one run in 25.
"""

from __future__ import annotations

import asyncio
import uuid
from decimal import Decimal
from typing import Any

import pytest
from langchain_core.messages import BaseMessage

from nexus_api.agent import repository as agent_repository
from nexus_api.core.config import Settings
from nexus_api.db.models import MessageStatus
from nexus_api.llm.generator import GenerationEvent, GenerationRequest, TextDelta
from nexus_api.rag import repository
from tests.conftest import TEST_USER_ID, wait_until
from tests.fakes import ScriptedAgentModel, ScriptedGenerator, agent_turn
from tests.integration.harness import (
    Serve,
    ask_sse,
    clean_chat_tables,
    fetch_value,
    get_messages,
    ingest_pdf,
    make_serve,
    new_conversation,
)
from tests.integration.test_agent import AGENT, _HalfSlowExecutor, _search

pytestmark = pytest.mark.integration

SLOW_WRITE_SECONDS = 0.5


@pytest.fixture(autouse=True)
async def _clean(migrated_settings: Settings) -> None:
    await clean_chat_tables(migrated_settings)


@pytest.fixture
def serve(migrated_settings: Settings) -> Serve:
    return make_serve(migrated_settings)


@pytest.fixture
def slow_cancelled_finalize(monkeypatch: pytest.MonkeyPatch) -> None:
    original = repository.finalize_generation

    async def slow(sessionmaker: Any, message_id: uuid.UUID, outcome: Any) -> None:
        if outcome.status == MessageStatus.CANCELLED:
            await asyncio.sleep(SLOW_WRITE_SECONDS)
        await original(sessionmaker, message_id, outcome)

    monkeypatch.setattr(repository, "finalize_generation", slow)


@pytest.fixture
def slow_cancelled_step(monkeypatch: pytest.MonkeyPatch) -> None:
    original = agent_repository.record_step

    async def slow(sessionmaker: Any, run_id: uuid.UUID, step: Any, **kwargs: Any) -> None:
        if step.status == "cancelled":
            await asyncio.sleep(SLOW_WRITE_SECONDS)
        await original(sessionmaker, run_id, step, **kwargs)

    monkeypatch.setattr(agent_repository, "record_step", slow)


def _two_deltas(_: GenerationRequest) -> list[GenerationEvent | Exception]:
    return [TextDelta(text="First words", block=0), TextDelta(text=" never sent", block=0)]


async def _disconnect_after_first_words(client: Any, conversation_id: str) -> None:
    async with client.stream(
        "POST", f"/api/v1/conversations/{conversation_id}/messages", json={"content": "Q?"}
    ) as response:
        async for line in response.aiter_lines():
            if "First words" in line:
                break  # leaving the block closes the connection mid-stream


@pytest.mark.usefixtures("slow_cancelled_finalize")
async def test_a_free_slot_means_the_cancelled_answer_is_stored(serve: Serve) -> None:
    generator = ScriptedGenerator(_two_deltas, hold=asyncio.Event())
    async with serve(generator) as (app, client):
        await ingest_pdf(client, "Content.")
        conversation_id = await new_conversation(client)
        await _disconnect_after_first_words(client, conversation_id)
        await wait_until(lambda: generator.closed_early == 1)
        await wait_until(lambda: app.state.chat_service.slots.active == 0)
        messages = await get_messages(client, conversation_id)

    assert (messages[1]["status"], messages[1]["content"]) == ("cancelled", "First words")


@pytest.mark.usefixtures("slow_cancelled_step")
async def test_a_free_slot_means_the_cancelled_tool_step_is_stored(serve: Serve) -> None:
    def script(index: int, messages: list[BaseMessage], choice: str) -> list[Any]:
        return agent_turn(
            tool_calls=[("list_documents", {"filename_contains": None}), _search("slow")]
        )

    executor = _HalfSlowExecutor()
    async with serve(None, agent_model=ScriptedAgentModel(script), tool_executor=executor) as (
        app,
        client,
    ):
        conversation_id = await new_conversation(client)
        task = asyncio.create_task(ask_sse(client, conversation_id, "Q?", **AGENT))
        await asyncio.wait_for(executor.searching.wait(), 10)
        await asyncio.sleep(0.2)  # let the finished step be written
        task.cancel()
        await wait_until(lambda: app.state.agent_service.slots.active == 0)
        await wait_until(lambda: app.state.chat_service.slots.active == 0)
        messages = await get_messages(client, conversation_id)

    steps = messages[1]["agent"]["steps"]
    assert [(s["name"], s["status"]) for s in steps] == [
        ("claude", "ok"),
        ("list_documents", "ok"),
        ("search_documents", "cancelled"),
    ]
    assert messages[1]["agent"]["status"] == "cancelled"


@pytest.mark.usefixtures("slow_cancelled_finalize")
async def test_shutdown_waits_for_the_cancelled_answer_and_leaks_no_connection(
    serve: Serve, migrated_settings: Settings
) -> None:
    generator = ScriptedGenerator(_two_deltas, hold=asyncio.Event())
    async with serve(generator) as (_, client):
        await ingest_pdf(client, "Content.")
        conversation_id = await new_conversation(client)
        await _disconnect_after_first_words(client, conversation_id)
        await wait_until(lambda: generator.closed_early == 1)
        # Shut down at once, while the cancelled outcome is still being written.

    status = await fetch_value(
        migrated_settings,
        "SELECT status FROM messages WHERE conversation_id = $1 AND role = 'assistant'",
        uuid.UUID(conversation_id),
    )
    open_connections = await fetch_value(
        migrated_settings,
        "SELECT count(*) FROM pg_stat_activity WHERE application_name = 'nexus-api'"
        " AND datname = $1",
        migrated_settings.postgres_db,
    )
    assert status == "cancelled"
    assert open_connections == 0


@pytest.fixture
def slow_settle(monkeypatch: pytest.MonkeyPatch) -> None:
    original = repository.settle_usage

    async def slow(sessionmaker: Any, usage_id: uuid.UUID, cost: Decimal) -> None:
        await asyncio.sleep(SLOW_WRITE_SECONDS)
        await original(sessionmaker, usage_id, cost)

    monkeypatch.setattr(repository, "settle_usage", slow)


@pytest.mark.usefixtures("slow_settle")
async def test_a_free_slot_means_an_abandoned_runs_reservation_is_released(
    serve: Serve, migrated_settings: Settings
) -> None:
    """The stream never started: the admission reservation is settled to zero, the
    message and run are closed, and only then are the slots given back, even when the
    request is cancelled again while those writes run."""
    model = ScriptedAgentModel(lambda *_: agent_turn("unused"))
    async with serve(None, agent_model=model) as (app, client):
        conversation_id = await new_conversation(client)
        agent = app.state.agent_service
        prepared = await agent.prepare(uuid.UUID(conversation_id), "Q?", owner_id=TEST_USER_ID)
        cleanup = asyncio.create_task(agent.abandon(prepared))
        await asyncio.sleep(0.05)
        cleanup.cancel()  # cancelled again mid-write
        await asyncio.gather(cleanup, return_exceptions=True)
        assert agent.slots.active == 1, "held while the settlement is still being written"
        await wait_until(lambda: agent.slots.active == 0)
        await wait_until(lambda: app.state.chat_service.slots.active == 0)
        usage = await fetch_value(
            migrated_settings,
            "SELECT cost_usd FROM llm_usage WHERE id = $1",
            prepared.first_usage_id,
        )
        messages = await get_messages(client, conversation_id)

    assert usage == Decimal(0)
    assert messages[1]["status"] == "cancelled"
    assert messages[1]["agent"]["status"] == "cancelled"
