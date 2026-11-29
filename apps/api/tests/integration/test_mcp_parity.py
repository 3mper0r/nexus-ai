"""Direct vs MCP tool execution: identical agent behaviour over real PostgreSQL.

The MCP backend runs our FastMCP server in-memory over a ``DatabaseToolExecutor`` on the
same database and (hash) embedder as the app, so any difference comes from the MCP
round trip itself: schema, validation, structured results, evidence rebuilding.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest
from fastmcp import Client
from langchain_core.messages import BaseMessage

from nexus_api.agent.tools import DatabaseToolExecutor
from nexus_api.core.config import Settings
from nexus_api.db.engine import create_engine, create_sessionmaker
from nexus_api.embeddings.provider import EmbedderProvider
from nexus_api.llm.generator import CitationRef
from nexus_api.mcp.client import McpToolExecutor
from nexus_api.mcp.server import McpScope, build_server
from tests.conftest import TEST_USER_ID, principal_for
from tests.fakes import HashEmbedder, ScriptedAgentModel, agent_turn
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


@pytest.fixture(autouse=True)
async def _clean(migrated_settings: Settings) -> None:
    await clean_chat_tables(migrated_settings)


@pytest.fixture
def serve(migrated_settings: Settings) -> Serve:
    return make_serve(migrated_settings)


@pytest.fixture
async def db_executor(migrated_settings: Settings) -> AsyncIterator[DatabaseToolExecutor]:
    engine = create_engine(migrated_settings)
    try:
        yield DatabaseToolExecutor(
            create_sessionmaker(engine), EmbedderProvider.ready(HashEmbedder()), migrated_settings
        )
    finally:
        await engine.dispose()


def _script(holder: dict[str, str]) -> Any:
    def script(index: int, messages: list[BaseMessage], choice: str) -> list[Any]:
        if index == 0:
            return agent_turn(
                "Looking.",
                tool_calls=[
                    ("list_documents", {"filename_contains": "hand"}),
                    (
                        "search_documents",
                        {"query": "glaciers valleys", "document_ids": None, "top_k": 3},
                    ),
                    ("read_pages", {"document_id": holder["doc"], "page_start": 2, "page_end": 2}),
                ],
            )
        # Cite the first block of each search result sent (search, then read_pages).
        cites = [
            CitationRef(block=0, search_result_index=i, start_block_index=0, end_block_index=1)
            for i in range(2)
        ]
        return agent_turn("They carve valleys.", citations=cites)

    return script


def _comparable(events: list[Event]) -> dict[str, Any]:
    return {
        "tool_results": [
            (d["name"], d["status"], json.dumps(d["summary"], sort_keys=True))
            for n, d in sorted(
                ((n, d) for n, d in events if n == "tool_result"), key=lambda e: e[1]["step"]
            )
        ],
        "citations": [
            (d["number"], d["document_id"], d["page_start"], d["text"])
            for n, d in events
            if n == "citation"
        ],
        "done": {k: v for k, v in events[-1][1].items() if k in ("status", "grounded", "agent")},
    }


async def _run(
    serve: Serve, executor: Any, pages: tuple[str, ...], script: Any = _script, **overrides: Any
) -> tuple[Any, Any]:
    holder: dict[str, str] = {}
    async with serve(
        None, agent_model=ScriptedAgentModel(script(holder)), tool_executor=executor, **overrides
    ) as (_, client):
        holder["doc"] = await ingest_pdf(client, *pages)
        conversation_id = await new_conversation(client)
        _, events, _ = await ask_sse(client, conversation_id, "What do glaciers do?", mode="agent")
        messages = await get_messages(client, conversation_id)
    return _comparable(events), messages[1]


async def test_mcp_backend_behaves_exactly_like_direct_execution(
    serve: Serve, migrated_settings: Settings, db_executor: DatabaseToolExecutor
) -> None:
    pages = ("Glaciers carve deep valleys over centuries.", "Moraines mark former ice edges.")
    direct, direct_message = await _run(serve, None, pages)

    await clean_chat_tables(migrated_settings)
    mcp = McpToolExecutor.in_memory(
        build_server(db_executor, max_result_chars=12_000, scope=McpScope.delegated())
    )
    await mcp.start()
    try:
        via_mcp, mcp_message = await _run(serve, mcp, pages)
    finally:
        await mcp.aclose()

    assert mcp.problem is None

    # Ids differ between the two ingestions; compare everything else.
    def normalise(value: Any) -> Any:
        return json.loads(
            json.dumps(value)
            .replace(direct_message["citations"][0]["document_id"], "DOC")
            .replace(mcp_message["citations"][0]["document_id"], "DOC")
        )

    assert direct["citations"], "the scenario cites evidence"
    assert [c[2:] for c in normalise(via_mcp["citations"])] == [
        c[2:] for c in normalise(direct["citations"])
    ]
    assert (
        [(n, s) for n, s, _ in via_mcp["tool_results"]]
        == [(n, s) for n, s, _ in direct["tool_results"]]
        == [("list_documents", "ok"), ("search_documents", "ok"), ("read_pages", "ok")]
    )
    assert normalise(via_mcp["done"]) == normalise(direct["done"])
    assert mcp_message["content"] == direct_message["content"]
    assert [s["status"] for s in mcp_message["agent"]["steps"]] == [
        s["status"] for s in direct_message["agent"]["steps"]
    ]


async def test_resources_read_the_real_library(
    serve: Serve, db_executor: DatabaseToolExecutor
) -> None:
    async with serve(None) as (_, client):
        document_id = await ingest_pdf(client, "Page one text.", "Second page here.")

    async with Client(
        build_server(db_executor, max_result_chars=12_000, scope=McpScope.external(TEST_USER_ID))
    ) as mcp:
        listed = json.loads((await mcp.read_resource("nexus://documents"))[0].text)
        page = (await mcp.read_resource(f"nexus://documents/{document_id}/pages/2"))[0].text
        missing = await mcp.call_tool(
            "read_pages",
            {"document_id": "00000000-0000-4000-8000-000000000000", "page_start": 1, "page_end": 1},
            raise_on_error=False,
        )

    assert [d["document_id"] for d in listed["documents"]] == [document_id]
    assert page == "Second page here."
    assert missing.is_error
    assert "no ready document" in missing.content[0].text


def _greedy_script(holder: dict[str, str]) -> Any:
    """Asks for more tools and more text than the limits allow."""

    def script(index: int, messages: list[BaseMessage], choice: str) -> list[Any]:
        if index == 0:
            return agent_turn(
                "Reading everything.",
                tool_calls=[
                    ("read_pages", {"document_id": holder["doc"], "page_start": 1, "page_end": 2}),
                    ("search_documents", {"query": "glaciers", "document_ids": None, "top_k": 5}),
                    ("list_documents", {"filename_contains": None}),
                ],
            )
        cites = [
            CitationRef(block=0, search_result_index=0, start_block_index=0, end_block_index=1)
        ]
        return agent_turn("Glaciers carve valleys.", citations=cites)

    return script


async def test_limits_apply_identically_through_mcp(
    serve: Serve, migrated_settings: Settings, db_executor: DatabaseToolExecutor
) -> None:
    """The tool-call cap and the retrieved-text budget are enforced by the agent, before
    and after the backend: MCP neither bypasses nor changes them."""
    long_page = "Glaciers carve deep valleys over centuries. " * 60  # about 2,600 characters
    pages = (long_page, long_page.replace("Glaciers", "Moraines"))
    limits = {"agent_max_tool_calls": 2, "agent_max_tool_result_chars": 1_000}
    direct, direct_message = await _run(serve, None, pages, _greedy_script, **limits)

    await clean_chat_tables(migrated_settings)
    mcp = McpToolExecutor.in_memory(
        build_server(db_executor, max_result_chars=12_000, scope=McpScope.delegated())
    )
    await mcp.start()
    try:
        via_mcp, mcp_message = await _run(serve, mcp, pages, _greedy_script, **limits)
    finally:
        await mcp.aclose()

    statuses = [(n, s) for n, s, _ in direct["tool_results"]]
    assert statuses == [(n, s) for n, s, _ in via_mcp["tool_results"]]
    assert statuses[-1] == ("list_documents", "refused"), statuses  # over the cap
    assert direct["done"]["agent"]["stop_reason"] == "max_tool_calls"
    assert via_mcp["done"]["agent"] == direct["done"]["agent"]
    # The retrieved-text grant trims both backends to the same text.
    direct_text = sum(len(c[3]) for c in direct["citations"])
    assert direct_text <= limits["agent_max_tool_result_chars"]
    assert [c[2:] for c in via_mcp["citations"]] == [c[2:] for c in direct["citations"]]
    assert mcp_message["agent"]["tool_calls"] == direct_message["agent"]["tool_calls"] == 2


async def test_mcp_backend_keeps_users_apart(
    serve: Serve, migrated_settings: Settings, db_executor: DatabaseToolExecutor
) -> None:
    """The API's MCP child receives the run's owner as request metadata (ADR 0033):
    user B's agent, on the MCP backend, cannot list, search or read user A's document."""
    async with serve(None) as (_, client):  # user A (the test user) owns the document
        a_doc = await ingest_pdf(client, "Glaciers carve deep valleys over centuries.")
    b = uuid.uuid4()
    await fetch_value(
        migrated_settings, "INSERT INTO users (id, email) VALUES ($1, $2)", b, f"{b.hex[:8]}@b.test"
    )

    def script(index: int, messages: list[BaseMessage], choice: str) -> list[Any]:
        if index == 0:
            return agent_turn(
                "Looking.",
                tool_calls=[
                    ("list_documents", {"filename_contains": None}),
                    ("search_documents", {"query": "glaciers", "document_ids": None, "top_k": 3}),
                    ("read_pages", {"document_id": a_doc, "page_start": 1, "page_end": 1}),
                ],
            )
        return agent_turn("Nothing found.")

    mcp = McpToolExecutor.in_memory(
        build_server(db_executor, max_result_chars=12_000, scope=McpScope.delegated())
    )
    await mcp.start()
    try:
        async with serve(
            None,
            agent_model=ScriptedAgentModel(script),
            tool_executor=mcp,
            principal=principal_for(b, "b@b.test"),
        ) as (_, client):
            conversation_id = await new_conversation(client)
            _, events, _ = await ask_sse(client, conversation_id, "Glaciers?", mode="agent")
    finally:
        await mcp.aclose()

    results = {d["name"]: d for n, d in events if n == "tool_result"}
    assert results["list_documents"]["summary"]["count"] == 0
    assert results["search_documents"]["summary"]["hits"] == 0
    assert results["read_pages"]["status"] == "error"
    assert not [d for n, d in events if n == "citation"]
