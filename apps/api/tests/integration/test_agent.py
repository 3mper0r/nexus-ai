"""Agent mode end to end: real uvicorn, real PostgreSQL, real tools, scripted model.

The model is scripted (``ScriptedAgentModel``); everything else is real: the LangGraph
loop, the tool executor over PostgreSQL, the ledger, persistence and the SSE stream.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import MutableMapping
from decimal import Decimal
from typing import Any

import pytest
from langchain_core.messages import BaseMessage, HumanMessage, ToolMessage

from nexus_api.agent.prompt import FINAL_ANSWER_NOTICE
from nexus_api.agent.tools import (
    DatabaseToolExecutor,
    ReadPagesInput,
    SearchDocumentsInput,
    ToolOutcome,
    _Input,
)
from nexus_api.api.v1.conversations import answer_response
from nexus_api.core.config import Settings
from nexus_api.llm.generator import CitationRef, GenerationError
from tests.conftest import TEST_USER_ID, wait_until
from tests.fakes import ScriptedAgentModel, agent_turn
from tests.integration.harness import (
    Event,
    Serve,
    ask_sse,
    clean_chat_tables,
    fetch_value,
    get_messages,
    ingest_pdf,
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


def _cite(index: int, document_id: str | None = None) -> CitationRef:
    return CitationRef(
        block=0,
        search_result_index=index,
        start_block_index=0,
        end_block_index=1,
        source=f"nexus://documents/{document_id}" if document_id else None,
    )


def _names(events: list[Event]) -> list[str]:
    return [name for name, _ in events]


def _done(events: list[Event]) -> dict[str, Any]:
    return next(data for name, data in events if name == "done")


async def _ledger(settings: Settings) -> list[dict[str, Any]]:
    rows = await fetch_value(
        settings,
        "SELECT coalesce(json_agg(json_build_object('kind', kind, 'run_id', run_id,"
        " 'reserved', reserved_cost_usd, 'cost', cost_usd) ORDER BY created_at), '[]')"
        " FROM llm_usage",
    )
    result: list[dict[str, Any]] = json.loads(rows)
    return result


async def _run_row(settings: Settings) -> dict[str, Any]:
    row = await fetch_value(
        settings,
        "SELECT row_to_json(r) FROM (SELECT status, stop_reason, model_calls, tool_calls,"
        " cost_usd FROM agent_runs) r",
    )
    result: dict[str, Any] = json.loads(row)
    return result


# --- happy path ----------------------------------------------------------------------------


async def test_agent_searches_then_answers_with_validated_citations(
    serve: Serve, migrated_settings: Settings
) -> None:
    holder: dict[str, str] = {}

    def script(index: int, messages: list[BaseMessage], choice: str) -> list[Any]:
        if index == 0:
            return agent_turn("Searching the handbook.", tool_calls=[_search("glaciers")])
        return agent_turn("They carve valleys.", citations=[_cite(0, holder["doc"])])

    model = ScriptedAgentModel(script)
    async with serve(None, agent_model=model) as (_, client):
        holder["doc"] = await ingest_pdf(client, "Glaciers carve deep valleys over centuries.")
        conversation_id = await new_conversation(client)
        status, events, _ = await ask_sse(client, conversation_id, "What do glaciers do?", **AGENT)
        messages = await get_messages(client, conversation_id)

    assert status == 200
    assert _names(events) == [
        "meta",
        "step",
        "delta",
        "tool_call",
        "tool_result",
        "step",
        "delta",
        "citation",
        "delta",
        "done",
    ]
    meta = events[0][1]
    assert meta["mode"] == "agent"
    assert meta["limits"]["max_model_calls"] == 6
    tool_result = events[4][1]
    assert tool_result["status"] == "ok"
    assert 1 in tool_result["summary"]["documents"][0]["pages"]
    citation = events[7][1]
    assert (citation["number"], citation["page_start"]) == (1, 1)
    assert citation["text"] == "Glaciers carve deep valleys over centuries."
    done = _done(events)
    assert (done["status"], done["grounded"]) == ("complete", True)
    assert done["agent"] == {
        "status": "complete",
        "stop_reason": None,
        "model_calls": 2,
        "tool_calls": 1,
    }
    # Second call: the tool result went back as search_result blocks, tools still allowed.
    second_messages, second_choice = model.calls[1]
    tool_message = second_messages[-1]
    assert isinstance(tool_message, ToolMessage)
    assert tool_message.content[0]["type"] == "search_result"  # type: ignore[index]
    assert second_choice == "auto"

    answer = messages[1]
    assert (answer["mode"], answer["status"]) == ("agent", "complete")
    assert answer["content"] == "They carve valleys.[1](#cite-1)"
    assert answer["citations"][0]["page_start"] == 1
    trace = answer["agent"]
    assert [(s["kind"], s["name"], s["status"]) for s in trace["steps"]] == [
        ("model", "claude", "ok"),
        ("tool", "search_documents", "ok"),
        ("model", "claude", "ok"),
    ]
    assert trace["steps"][1]["input"] == {"query": "glaciers", "document_ids": None, "top_k": None}
    assert trace["steps"][0]["summary"]["text"] == "Searching the handbook."
    serialized = json.dumps(trace)
    assert "Glaciers carve deep valleys" not in serialized, "no passage text in the trace"
    assert "thinking" not in serialized

    ledger = await _ledger(migrated_settings)
    assert [row["kind"] for row in ledger] == ["agent", "agent"]
    assert len({row["run_id"] for row in ledger}) == 1
    assert all(row["cost"] is not None for row in ledger)
    assert sum(Decimal(str(row["cost"])) for row in ledger) == pytest.approx(
        Decimal(str(done["cost_usd"]))
    )
    run = await _run_row(migrated_settings)
    assert (run["status"], run["model_calls"], run["tool_calls"]) == ("complete", 2, 1)


async def test_invalid_or_mismatched_citations_are_dropped(serve: Serve) -> None:
    def script(index: int, messages: list[BaseMessage], choice: str) -> list[Any]:
        if index == 0:
            return agent_turn(tool_calls=[_search("glaciers")])
        other = str(uuid.uuid4())
        return agent_turn("Unsupported claim.", citations=[_cite(5), _cite(0, other)])

    async with serve(None, agent_model=ScriptedAgentModel(script)) as (_, client):
        await ingest_pdf(client, "Glaciers carve deep valleys.")
        conversation_id = await new_conversation(client)
        _, events, _ = await ask_sse(client, conversation_id, "Q?", **AGENT)

    assert "citation" not in _names(events)
    assert (_done(events)["status"], _done(events)["grounded"]) == ("complete", False)


async def test_follow_up_sends_earlier_turns_as_plain_text(serve: Serve) -> None:
    model = ScriptedAgentModel(lambda index, messages, choice: agent_turn("Answer."))
    async with serve(None, agent_model=model) as (_, client):
        conversation_id = await new_conversation(client)
        await ask_sse(client, conversation_id, "First?", **AGENT)
        await ask_sse(client, conversation_id, "And then?", **AGENT)

    messages = model.calls[1][0]
    assert [type(m).__name__ for m in messages] == [
        "SystemMessage",
        "HumanMessage",
        "AIMessage",
        "HumanMessage",
    ]
    assert (messages[1].content, messages[2].content) == ("First?", "Answer.")


# --- tool validation and failures ------------------------------------------------------


async def test_invalid_arguments_and_unknown_tools_become_tool_errors(serve: Serve) -> None:
    def script(index: int, messages: list[BaseMessage], choice: str) -> list[Any]:
        if index == 0:
            return agent_turn(
                tool_calls=[
                    ("read_pages", {"document_id": "not-a-uuid", "page_start": 1, "page_end": 1}),
                    (
                        "read_pages",
                        {"document_id": str(uuid.uuid4()), "page_start": 1, "page_end": 9},
                    ),
                    ("search_documents", {"query": "x", "extra": 1}),
                    ("delete_everything", {}),
                ]
            )
        return agent_turn("I could not read those pages.")

    model = ScriptedAgentModel(script)
    async with serve(None, agent_model=model) as (_, client):
        conversation_id = await new_conversation(client)
        _, events, _ = await ask_sse(client, conversation_id, "Q?", **AGENT)

    results = sorted((d for n, d in events if n == "tool_result"), key=lambda d: d["step"])
    assert [(r["status"], r["summary"]["error"]) for r in results] == [
        ("error", "invalid_arguments"),
        ("error", "invalid_arguments"),
        ("error", "invalid_arguments"),
        ("error", "unknown_tool"),
    ]
    tool_messages = [m for m in model.calls[1][0] if isinstance(m, ToolMessage)]
    assert [m.status for m in tool_messages] == ["error"] * 4
    assert all(str(m.content).startswith("Error:") for m in tool_messages)
    assert _done(events)["status"] == "complete", "the run continues after tool errors"


class _BrokenExecutor:
    """search_documents raises; read_pages hangs past the tool timeout."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    async def execute(self, call: _Input, *, char_budget: int, owner_id: uuid.UUID) -> ToolOutcome:
        self.calls.append(type(call).__name__)
        if isinstance(call, SearchDocumentsInput):
            raise RuntimeError("database exploded")
        if isinstance(call, ReadPagesInput):
            await asyncio.sleep(30)
        raise AssertionError("unexpected tool")


async def test_tool_failures_and_timeouts_are_reported_to_the_model(serve: Serve) -> None:
    def script(index: int, messages: list[BaseMessage], choice: str) -> list[Any]:
        if index == 0:
            return agent_turn(
                tool_calls=[
                    _search("anything"),
                    (
                        "read_pages",
                        {"document_id": str(uuid.uuid4()), "page_start": 1, "page_end": 1},
                    ),
                ]
            )
        return agent_turn("The tools failed.")

    executor = _BrokenExecutor()
    model = ScriptedAgentModel(script)
    async with serve(
        None, agent_model=model, tool_executor=executor, agent_tool_timeout_seconds=0.2
    ) as (_, client):
        conversation_id = await new_conversation(client)
        _, events, _ = await ask_sse(client, conversation_id, "Q?", **AGENT)
        messages = await get_messages(client, conversation_id)

    results = sorted((d for n, d in events if n == "tool_result"), key=lambda d: d["step"])
    assert [r["summary"]["error"] for r in results] == ["tool_failed", "tool_timeout"]
    assert "database exploded" not in json.dumps(events), "internal errors are not exposed"
    assert _done(events)["status"] == "complete"
    assert [s["status"] for s in messages[1]["agent"]["steps"] if s["kind"] == "tool"] == [
        "error",
        "error",
    ]


class _CountingExecutor:
    def __init__(self, inner: Any) -> None:
        self.inner = inner
        self.count = 0

    async def execute(self, call: _Input, *, char_budget: int, owner_id: uuid.UUID) -> ToolOutcome:
        self.count += 1
        outcome: ToolOutcome = await self.inner.execute(
            call, char_budget=char_budget, owner_id=owner_id
        )
        return outcome


async def test_repeated_identical_calls_are_not_executed_again(
    serve: Serve, migrated_settings: Settings
) -> None:
    def script(index: int, messages: list[BaseMessage], choice: str) -> list[Any]:
        if index < 2:
            return agent_turn(tool_calls=[_search("glaciers")])
        return agent_turn("Done.")

    model = ScriptedAgentModel(script)
    async with serve(None, agent_model=model) as (app, client):
        executor = _CountingExecutor(
            DatabaseToolExecutor(
                app.state.sessionmaker, app.state.embedder_provider, migrated_settings
            )
        )
        app.state.agent_service._executor = executor
        await ingest_pdf(client, "Glaciers carve valleys.")
        conversation_id = await new_conversation(client)
        _, events, _ = await ask_sse(client, conversation_id, "Q?", **AGENT)

    statuses = [data["status"] for name, data in events if name == "tool_result"]
    assert statuses == ["ok", "repeated"]
    assert executor.count == 1
    repeated = [m for m in model.calls[2][0] if isinstance(m, ToolMessage)][-1]
    assert "Already called with the same arguments" in str(repeated.content)


# --- limits --------------------------------------------------------------------------------


async def test_tool_call_limit_refuses_extra_calls_and_forces_the_final_answer(
    serve: Serve, migrated_settings: Settings
) -> None:
    def script(index: int, messages: list[BaseMessage], choice: str) -> list[Any]:
        if choice == "auto":
            return agent_turn(tool_calls=[_search("a"), _search("b"), _search("c")])
        return agent_turn("Answer from what I have.")

    model = ScriptedAgentModel(script)
    async with serve(None, agent_model=model, agent_max_tool_calls=2) as (_, client):
        conversation_id = await new_conversation(client)
        _, events, _ = await ask_sse(client, conversation_id, "Q?", **AGENT)

    results = sorted((d for n, d in events if n == "tool_result"), key=lambda d: d["step"])
    assert [r["status"] for r in results] == ["ok", "ok", "refused"]
    assert [choice for _, choice in model.calls] == ["auto", "none"]
    final_messages = model.calls[1][0]
    assert isinstance(final_messages[-1], HumanMessage)
    assert final_messages[-1].content == FINAL_ANSWER_NOTICE
    done = _done(events)
    assert done["status"] == "complete"
    assert done["agent"]["stop_reason"] == "max_tool_calls"
    assert done["agent"]["tool_calls"] == 2
    assert (await _run_row(migrated_settings))["status"] == "limit_reached"


async def test_model_call_limit_makes_the_last_call_without_tools(serve: Serve) -> None:
    def script(index: int, messages: list[BaseMessage], choice: str) -> list[Any]:
        if choice == "auto":  # a model that would search forever
            return agent_turn(tool_calls=[_search(f"query {index}")])
        return agent_turn("Final.")

    model = ScriptedAgentModel(script)
    async with serve(None, agent_model=model, agent_max_model_calls=3) as (_, client):
        conversation_id = await new_conversation(client)
        _, events, _ = await ask_sse(client, conversation_id, "Q?", **AGENT)

    assert [choice for _, choice in model.calls] == ["auto", "auto", "none"]
    assert model.calls[2][0][-1].content == FINAL_ANSWER_NOTICE
    done = _done(events)
    assert done["agent"]["model_calls"] == 3
    assert done["agent"]["stop_reason"] == "max_model_calls"
    assert done["status"] == "complete"


async def test_run_budget_leaves_room_for_the_final_answer(
    serve: Serve, migrated_settings: Settings
) -> None:
    def script(index: int, messages: list[BaseMessage], choice: str) -> list[Any]:
        if choice == "auto":
            return agent_turn(tool_calls=[_search(f"q{index}")])
        return agent_turn("Final within budget.")

    model = ScriptedAgentModel(script)
    # Fits the first call (≈ $0.03 reserved), then not "one more tool step + final".
    async with serve(None, agent_model=model, agent_run_budget_usd=0.05) as (_, client):
        conversation_id = await new_conversation(client)
        _, events, _ = await ask_sse(client, conversation_id, "Q?", **AGENT)

    done = _done(events)
    assert [choice for _, choice in model.calls] == ["auto", "none"]
    assert done["agent"]["stop_reason"] == "run_budget"
    assert done["status"] == "complete"
    ledger = await _ledger(migrated_settings)
    worst_case = sum(Decimal(str(r["cost"] or r["reserved"])) for r in ledger)
    assert worst_case <= Decimal("0.05")


async def test_run_budget_too_small_for_an_answer_fails_safely(
    serve: Serve, migrated_settings: Settings
) -> None:
    def script(index: int, messages: list[BaseMessage], choice: str) -> list[Any]:
        return agent_turn(tool_calls=[_search(f"q{index}")])

    model = ScriptedAgentModel(script)
    async with serve(None, agent_model=model, agent_run_budget_usd=0.03) as (_, client):
        conversation_id = await new_conversation(client)
        _, events, _ = await ask_sse(client, conversation_id, "Q?", **AGENT)
        messages = await get_messages(client, conversation_id)

    assert len(model.calls) == 1, "no call is made that could exceed the run cap"
    error = next(data for name, data in events if name == "error")
    assert error["code"] == "agent_budget_exhausted"
    assert messages[1]["status"] == "failed"
    ledger = await _ledger(migrated_settings)
    assert sum(Decimal(str(r["cost"] or r["reserved"])) for r in ledger) <= Decimal("0.03")


async def test_daily_budget_exhausted_mid_run_stops_before_the_next_call(
    serve: Serve, migrated_settings: Settings
) -> None:
    hold = asyncio.Event()

    def script(index: int, messages: list[BaseMessage], choice: str) -> list[Any]:
        return agent_turn("Looking.", tool_calls=[_search(f"q{index}")])

    model = ScriptedAgentModel(script, hold=hold)
    async with serve(None, agent_model=model) as (_, client):
        conversation_id = await new_conversation(client)
        task = asyncio.create_task(ask_sse(client, conversation_id, "Q?", **AGENT))
        await asyncio.wait_for(model.started.wait(), 10)
        # Meanwhile, other answers use up the day's budget.
        await fetch_value(
            migrated_settings,
            "INSERT INTO llm_usage (id, model, reserved_cost_usd, cost_usd)"
            " VALUES ($1, 'claude-sonnet-5-5', 1, 0.999)",
            uuid.uuid4(),
        )
        hold.set()
        _, events, _ = await task

    assert len(model.calls) == 1
    error = next(data for name, data in events if name == "error")
    assert error["code"] == "llm_budget_exceeded"
    assert (await _run_row(migrated_settings))["stop_reason"] == "daily_budget"


async def test_hard_timeout_stops_the_run_and_keeps_partial_text(
    serve: Serve, migrated_settings: Settings
) -> None:
    hold = asyncio.Event()  # never set: the model hangs after its first delta
    model = ScriptedAgentModel(lambda i, m, c: agent_turn("Partial thought"), hold=hold)
    async with serve(None, agent_model=model, agent_timeout_seconds=0.5) as (app, client):
        conversation_id = await new_conversation(client)
        _, events, _ = await ask_sse(client, conversation_id, "Q?", **AGENT)
        messages = await get_messages(client, conversation_id)
        await wait_until(lambda: app.state.agent_service.slots.active == 0)

    error = next(data for name, data in events if name == "error")
    assert error["code"] == "agent_timeout"
    assert model.closed_early == 1, "the in-flight model stream was closed"
    assert (messages[1]["status"], messages[1]["content"]) == ("failed", "Partial thought")
    run = await _run_row(migrated_settings)
    assert (run["status"], run["stop_reason"]) == ("limit_reached", "timeout")


async def test_concurrent_agent_runs_are_limited(serve: Serve) -> None:
    hold = asyncio.Event()
    model = ScriptedAgentModel(lambda i, m, c: agent_turn("Working."), hold=hold)
    async with serve(None, agent_model=model, agent_max_concurrent_runs=1) as (_, client):
        first, second = await new_conversation(client), await new_conversation(client)
        task = asyncio.create_task(ask_sse(client, first, "Q?", **AGENT))
        await asyncio.wait_for(model.started.wait(), 10)
        status, _, error = await ask_sse(client, second, "Q?", **AGENT)
        rag_status, _, _ = await ask_sse(client, second, "Q?")  # RAG mode unaffected
        hold.set()
        await task

    assert status == 429
    assert error is not None
    assert error["error"]["code"] == "agent_busy"
    assert rag_status == 503, "RAG mode has its own answer generator (none configured here)"


# --- cancellation, recovery, transactions ---------------------------------------------------


async def test_client_disconnect_cancels_the_run(serve: Serve, migrated_settings: Settings) -> None:
    hold = asyncio.Event()
    model = ScriptedAgentModel(lambda i, m, c: agent_turn("Partial"), hold=hold)
    async with serve(None, agent_model=model) as (app, client):
        conversation_id = await new_conversation(client)
        task = asyncio.create_task(ask_sse(client, conversation_id, "Q?", **AGENT))
        await asyncio.wait_for(model.started.wait(), 10)
        task.cancel()
        await wait_until(lambda: model.closed_early == 1)
        await wait_until(lambda: app.state.agent_service.slots.active == 0)
        await wait_until(lambda: app.state.chat_service.slots.active == 0)
        messages = await get_messages(client, conversation_id)

    assert (messages[1]["status"], messages[1]["content"]) == ("cancelled", "Partial")
    assert (await _run_row(migrated_settings))["status"] == "cancelled"
    ledger = await _ledger(migrated_settings)
    assert ledger[0]["cost"] is None, "unknown usage: the reservation keeps counting"


async def test_response_that_never_starts_releases_everything(
    serve: Serve, migrated_settings: Settings
) -> None:
    model = ScriptedAgentModel(lambda i, m, c: agent_turn("Never."))
    async with serve(None, agent_model=model) as (app, client):
        conversation_id = await new_conversation(client)
        agent = app.state.agent_service
        prepared = await agent.prepare(uuid.UUID(conversation_id), "Q?", owner_id=TEST_USER_ID)

        async def send(message: MutableMapping[str, Any]) -> None:
            raise OSError("client went away")

        async def receive() -> dict[str, Any]:
            await asyncio.Event().wait()
            raise AssertionError("unreachable")

        scope = {"type": "http", "method": "POST", "path": "/", "headers": []}
        with pytest.raises(OSError, match="client went away"):
            await answer_response(agent, prepared)(scope, receive, send)
        messages = await get_messages(client, conversation_id)

    assert model.calls == []
    assert (agent.slots.active, app.state.chat_service.slots.active) == (0, 0)
    assert (messages[1]["status"], messages[1]["cost_usd"]) == ("cancelled", 0.0)
    assert (await _ledger(migrated_settings))[0]["cost"] == 0
    assert (await _run_row(migrated_settings))["status"] == "cancelled"


async def test_startup_marks_running_agent_runs_interrupted(
    serve: Serve, migrated_settings: Settings
) -> None:
    conversation_id, message_id, run_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    await fetch_value(
        migrated_settings,
        "WITH c AS (INSERT INTO conversations (id, owner_id, title) VALUES ($1, "
        "'00000000-0000-4000-8000-00000000a11c', 'Crashed') RETURNING id)"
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
    async with serve(None, agent_model=ScriptedAgentModel(lambda i, m, c: agent_turn("x"))) as (
        _,
        client,
    ):
        messages = await get_messages(client, str(conversation_id))

    assert messages[0]["status"] == "interrupted"
    assert messages[0]["agent"]["status"] == "interrupted"


async def test_no_database_connection_is_held_during_a_model_call(
    serve: Serve, migrated_settings: Settings
) -> None:
    hold = asyncio.Event()
    model = ScriptedAgentModel(lambda i, m, c: agent_turn("Working."), hold=hold)
    async with serve(None, agent_model=model) as (app, client):
        conversation_id = await new_conversation(client)
        task = asyncio.create_task(ask_sse(client, conversation_id, "Q?", **AGENT))
        await asyncio.wait_for(model.started.wait(), 10)
        checked_out = app.state.engine.pool.checkedout()
        in_transaction = await fetch_value(
            migrated_settings,
            "SELECT count(*) FROM pg_stat_activity WHERE application_name = 'nexus-api'"
            " AND state LIKE 'idle in transaction%'",
        )
        hold.set()
        await task

    assert checked_out == 0
    assert in_transaction == 0


# --- admission -----------------------------------------------------------------------------


async def test_agent_mode_admission_errors(serve: Serve) -> None:
    async with serve(None) as (_, client):  # no key: no agent model
        conversation_id = await new_conversation(client)
        no_key, _, no_key_error = await ask_sse(client, conversation_id, "Q?", **AGENT)
        scoped, _, scoped_error = await ask_sse(
            client, conversation_id, "Q?", mode="agent", document_ids=[str(uuid.uuid4())]
        )
        bad_mode, _, _ = await ask_sse(client, conversation_id, "Q?", mode="swarm")
        llm_status = (await client.get("/api/v1/llm/status")).json()

    assert no_key == 503
    assert no_key_error is not None
    assert no_key_error["error"]["code"] == "llm_not_configured"
    assert scoped == 422
    assert scoped_error is not None
    assert bad_mode == 422
    assert llm_status["agent"]["configured"] is False
    assert llm_status["agent"]["limits"]["run_budget_usd"] == 0.15


async def test_upstream_failure_is_reported_and_partial_text_kept(serve: Serve) -> None:
    def script(index: int, messages: list[BaseMessage], choice: str) -> list[Any]:
        return [
            *agent_turn("Half an answer")[:1],
            GenerationError("llm_unavailable", "Claude is temporarily unavailable.", True),
        ]

    async with serve(None, agent_model=ScriptedAgentModel(script)) as (_, client):
        conversation_id = await new_conversation(client)
        _, events, _ = await ask_sse(client, conversation_id, "Q?", **AGENT)
        messages = await get_messages(client, conversation_id)

    error = next(data for name, data in events if name == "error")
    assert (error["code"], error["retryable"]) == ("llm_unavailable", True)
    assert (messages[1]["status"], messages[1]["content"]) == ("failed", "Half an answer")
    assert messages[1]["agent"]["steps"][0]["status"] == "failed"


class _HalfSlowExecutor:
    """list_documents answers at once; search_documents hangs until cancelled."""

    def __init__(self) -> None:
        self.listed = asyncio.Event()
        self.searching = asyncio.Event()

    async def execute(self, call: _Input, *, char_budget: int, owner_id: uuid.UUID) -> ToolOutcome:
        if isinstance(call, SearchDocumentsInput):
            self.searching.set()
            await asyncio.sleep(60)
        self.listed.set()
        return ToolOutcome(content="[]", summary={"count": 0, "documents": []})


async def test_stopping_mid_batch_keeps_finished_tool_steps(
    serve: Serve, migrated_settings: Settings
) -> None:
    """Regression: tool steps were persisted only after the whole batch, so a run
    stopped mid-batch lost the steps that had already finished."""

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
        await asyncio.wait_for(executor.listed.wait(), 10)
        await asyncio.wait_for(executor.searching.wait(), 10)
        await asyncio.sleep(0.2)  # let the finished step be written
        task.cancel()
        await wait_until(lambda: app.state.agent_service.slots.active == 0)
        await wait_until(lambda: app.state.chat_service.slots.active == 0)
        messages = await get_messages(client, conversation_id)

    steps = messages[1]["agent"]["steps"]
    assert [(s["kind"], s["name"], s["status"]) for s in steps] == [
        ("model", "claude", "ok"),
        ("tool", "list_documents", "ok"),
        ("tool", "search_documents", "cancelled"),
    ]
    assert messages[1]["agent"]["status"] == "cancelled"
    assert messages[1]["agent"]["tool_calls"] == 1


async def test_run_cap_below_one_call_releases_the_admission_reservation(
    serve: Serve, migrated_settings: Settings
) -> None:
    """Regression: when the run cap cannot fit even the first call, no call is made,
    and the reservation taken at admission must not stay as phantom spend."""
    model = ScriptedAgentModel(lambda i, m, c: agent_turn("Never."))
    async with serve(None, agent_model=model, agent_run_budget_usd=0.001) as (_, client):
        conversation_id = await new_conversation(client)
        _, events, _ = await ask_sse(client, conversation_id, "Q?", **AGENT)

    assert model.calls == []
    error = next(data for name, data in events if name == "error")
    assert error["code"] == "agent_budget_exhausted"
    ledger = await _ledger(migrated_settings)
    assert [Decimal(str(row["cost"])) for row in ledger] == [Decimal(0)]
