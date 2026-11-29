"""Regression tests for the M3 audit findings (each reproduced before the fix)."""

from __future__ import annotations

import asyncio
import json
import uuid
from decimal import Decimal
from typing import Any

import httpx2
import pytest
from langchain_core.messages import BaseMessage
from pydantic import SecretStr

from nexus_api.agent import repository as agent_repository
from nexus_api.agent.graph import StepRecord
from nexus_api.agent.model import ClaudeAgentModel
from nexus_api.agent.tools import TOOL_SCHEMAS, ToolOutcome, _Input
from nexus_api.core.config import Settings
from nexus_api.db.engine import create_engine, create_sessionmaker
from tests.conftest import wait_until
from tests.fakes import ScriptedAgentModel, agent_turn
from tests.integration.harness import (
    Serve,
    ask_sse,
    clean_chat_tables,
    fetch_value,
    get_messages,
    make_serve,
    new_conversation,
)

pytestmark = pytest.mark.integration

AGENT = {"mode": "agent"}


@pytest.fixture(autouse=True)
async def _clean(migrated_settings: Settings) -> None:
    await clean_chat_tables(migrated_settings)


@pytest.fixture
def serve(migrated_settings: Settings) -> Serve:
    return make_serve(migrated_settings)


def _search(query: str) -> tuple[str, dict[str, object]]:
    return ("search_documents", {"query": query, "document_ids": None, "top_k": None})


async def _ledger_costs(settings: Settings) -> list[Any]:
    rows = await fetch_value(
        settings,
        "SELECT coalesce(json_agg(cost_usd ORDER BY created_at), '[]') FROM llm_usage",
    )
    result: list[Any] = json.loads(rows)
    return result


# --- A1: parallel tools could exceed the retrieved-text budget --------------------------


class _GreedyExecutor:
    """Returns exactly as much text as it is allowed to, and records the grants."""

    def __init__(self) -> None:
        self.granted: list[int] = []

    async def execute(self, call: _Input, *, char_budget: int, owner_id: uuid.UUID) -> ToolOutcome:
        self.granted.append(char_budget)
        await asyncio.sleep(0.05)  # overlap with the other parallel calls
        return ToolOutcome(content="x" * char_budget, summary={"hits": 1}, chars=char_budget)


async def test_parallel_tools_cannot_exceed_the_retrieved_text_budget(serve: Serve) -> None:
    def script(index: int, messages: list[BaseMessage], choice: str) -> list[Any]:
        if index == 0:
            return agent_turn(tool_calls=[_search("a"), _search("b"), _search("c")])
        return agent_turn("Done.")

    executor = _GreedyExecutor()
    async with serve(
        None,
        agent_model=ScriptedAgentModel(script),
        tool_executor=executor,
        agent_max_tool_result_chars=1_000,
    ) as (_, client):
        conversation_id = await new_conversation(client)
        await ask_sse(client, conversation_id, "Q?", **AGENT)

    assert sum(executor.granted) <= 1_000, executor.granted


# --- A2: an HTTP error before the stream started kept a phantom reservation ---------------


def _overloaded(request: httpx2.Request) -> httpx2.Response:
    return httpx2.Response(
        529, json={"type": "error", "error": {"type": "overloaded_error", "message": "busy"}}
    )


async def test_rejected_request_releases_its_reservation(
    serve: Serve, migrated_settings: Settings
) -> None:
    """Anthropic does not bill a request it rejects with an HTTP error before streaming;
    keeping its worst-case reservation would burn the daily budget on outages."""
    settings = migrated_settings.model_copy(
        update={"anthropic_api_key": SecretStr("sk-ant-test-key-000000"), "llm_max_retries": 0}
    )
    client = httpx2.AsyncClient(
        transport=httpx2.MockTransport(_overloaded), base_url="https://api.anthropic.com"
    )
    model = ClaudeAgentModel(settings, TOOL_SCHEMAS, http_client=client)
    async with serve(None, agent_model=model) as (_, http):
        conversation_id = await new_conversation(http)
        _, events, _ = await ask_sse(http, conversation_id, "Q?", **AGENT)
    await client.aclose()

    error = next(data for name, data in events if name == "error")
    assert error["code"] == "llm_unavailable"
    assert await _ledger_costs(migrated_settings) == [0]


# --- A3: concurrent step writes could move run counters backwards ------------------------


async def test_run_counters_never_move_backwards(migrated_settings: Settings) -> None:
    """Parallel tool steps commit in any order; a late commit of an earlier count must
    not overwrite a higher one."""
    engine = create_engine(migrated_settings)
    sessionmaker = create_sessionmaker(engine)
    conversation_id, message_id, run_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    await fetch_value(
        migrated_settings,
        "WITH c AS (INSERT INTO conversations (id, owner_id, title) VALUES ($1, "
        "'00000000-0000-4000-8000-00000000a11c', 't') RETURNING id)"
        " INSERT INTO messages (id, conversation_id, role, mode, content, status, citations,"
        " retrieved) SELECT $2, id, 'assistant', 'agent', '', 'streaming', '[]', '[]' FROM c",
        conversation_id,
        message_id,
    )
    await fetch_value(
        migrated_settings,
        "INSERT INTO agent_runs (id, conversation_id, message_id, status, limits)"
        " VALUES ($1, $2, $3, 'running', '{}')",
        run_id,
        conversation_id,
        message_id,
    )
    try:
        for ordinal, count in ((1, 2), (2, 1)):  # the second write carries an older count
            await agent_repository.record_step(
                sessionmaker,
                run_id,
                StepRecord(ordinal=ordinal, kind="tool", name="search_documents", status="ok"),
                model_calls=1,
                tool_calls=count,
                run_cost=Decimal("0.01") / count,
            )
    finally:
        await engine.dispose()

    row = json.loads(
        await fetch_value(
            migrated_settings,
            "SELECT row_to_json(r) FROM (SELECT tool_calls, cost_usd FROM agent_runs) r",
        )
    )
    assert row["tool_calls"] == 2
    assert Decimal(str(row["cost_usd"])) == Decimal("0.01")


# --- A4: a model call cancelled in flight left no step in the trace -----------------------


async def test_cancelled_model_call_appears_in_the_trace(serve: Serve) -> None:
    hold = asyncio.Event()
    model = ScriptedAgentModel(lambda i, m, c: agent_turn("Partial"), hold=hold)
    async with serve(None, agent_model=model) as (app, client):
        conversation_id = await new_conversation(client)
        task = asyncio.create_task(ask_sse(client, conversation_id, "Q?", **AGENT))
        await asyncio.wait_for(model.started.wait(), 10)
        task.cancel()
        await wait_until(lambda: model.closed_early == 1)
        await wait_until(lambda: app.state.agent_service.slots.active == 0)
        await asyncio.sleep(0.3)
        messages = await get_messages(client, conversation_id)

    agent = messages[1]["agent"]
    assert [(s["kind"], s["status"]) for s in agent["steps"]] == [("model", "cancelled")]
    assert agent["model_calls"] == 1


# --- A5: live tool_call events showed raw, unvalidated arguments --------------------------


async def test_tool_call_events_show_validated_input_only(serve: Serve) -> None:
    def script(index: int, messages: list[BaseMessage], choice: str) -> list[Any]:
        if index == 0:
            return agent_turn(
                tool_calls=[
                    (
                        "search_documents",
                        {"query": "  padded  ", "document_ids": None, "top_k": None},
                    ),
                    ("search_documents", {"query": "x", "injected": "<b>" * 500}),
                ]
            )
        return agent_turn("Done.")

    async with serve(None, agent_model=ScriptedAgentModel(script)) as (_, client):
        conversation_id = await new_conversation(client)
        _, events, _ = await ask_sse(client, conversation_id, "Q?", **AGENT)

    calls = sorted((d for n, d in events if n == "tool_call"), key=lambda d: d["step"])
    assert calls[0]["input"] == {"query": "padded", "document_ids": None, "top_k": None}
    assert calls[1]["input"] == {}, "invalid input is never echoed"


# --- A6: a short (valid) timeout setting disabled tools entirely --------------------------


async def test_short_timeout_still_allows_tools(serve: Serve) -> None:
    def script(index: int, messages: list[BaseMessage], choice: str) -> list[Any]:
        if index == 0:
            return agent_turn(tool_calls=[_search("glaciers")])
        return agent_turn("Done.")

    async with serve(None, agent_model=ScriptedAgentModel(script), agent_timeout_seconds=30) as (
        _,
        client,
    ):
        conversation_id = await new_conversation(client)
        _, events, _ = await ask_sse(client, conversation_id, "Q?", **AGENT)

    results = [d for n, d in events if n == "tool_result"]
    assert [r["status"] for r in results] == ["ok"]


class _CountingExecutor:
    def __init__(self) -> None:
        self.count = 0

    async def execute(self, call: _Input, *, char_budget: int, owner_id: uuid.UUID) -> ToolOutcome:
        self.count += 1
        await asyncio.sleep(0.05)
        return ToolOutcome(content="[]", summary={"hits": 0, "documents": []})


async def test_identical_calls_in_one_parallel_batch_run_once(serve: Serve) -> None:
    def script(index: int, messages: list[BaseMessage], choice: str) -> list[Any]:
        if index == 0:
            return agent_turn(tool_calls=[_search("same"), _search("same")])
        return agent_turn("Done.")

    executor = _CountingExecutor()
    async with serve(None, agent_model=ScriptedAgentModel(script), tool_executor=executor) as (
        _,
        client,
    ):
        conversation_id = await new_conversation(client)
        _, events, _ = await ask_sse(client, conversation_id, "Q?", **AGENT)

    results = sorted((d for n, d in events if n == "tool_result"), key=lambda d: d["step"])
    assert [r["status"] for r in results] == ["ok", "repeated"]
    assert executor.count == 1
