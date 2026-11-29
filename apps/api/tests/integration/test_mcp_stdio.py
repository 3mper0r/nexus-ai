"""The real stdio MCP backend end to end (M4, ADR 0026/0027): markers ``integration`` and
``model``, since the child loads the embedding model.

Unlike ``test_mcp_parity.py`` (in-memory transport), this starts the API exactly as
production does with ``AGENT_TOOL_BACKEND=mcp``: the app spawns ``python -m
nexus_api.mcp`` as a child process and talks to it over stdin/stdout. Checked here:
tool discovery against the pinned schemas, all three tools from an agent run, citations
on the right pages, the child's environment (no API keys), cancellation of an
in-flight call, and that no child process survives shutdown.
"""

from __future__ import annotations

import asyncio
import os
import uuid
from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import BaseMessage

from nexus_api.agent.tools import ReadPagesInput, SearchDocumentsInput
from nexus_api.core.config import Settings
from nexus_api.embeddings.base import Embedder
from nexus_api.llm.generator import CitationRef
from nexus_api.mcp.client import McpToolExecutor
from tests.conftest import TEST_USER_ID, wait_until
from tests.fakes import ScriptedAgentModel, agent_turn
from tests.integration.harness import (
    ask_sse,
    clean_chat_tables,
    get_messages,
    ingest_pdf,
    make_serve,
    new_conversation,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.model,
    pytest.mark.skipif(not Path("/proc/self/stat").exists(), reason="needs Linux /proc"),
]

CANARIES = {"ANTHROPIC_API_KEY": "sk-ant-canary", "LANGFUSE_SECRET_KEY": "sk-lf-canary"}


def _mcp_children() -> dict[int, bytes]:
    """Our direct child processes running the MCP server: pid -> environment block."""
    children: dict[int, bytes] = {}
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            cmdline = (entry / "cmdline").read_bytes()
            ppid = int((entry / "stat").read_text().rsplit(")", 1)[1].split()[1])
            environ = (entry / "environ").read_bytes() if ppid == os.getpid() else b""
        except (OSError, ValueError, IndexError):
            continue
        if ppid == os.getpid() and b"nexus_api.mcp" in cmdline:
            children[int(entry.name)] = environ
    return children


async def _gone(pids: set[int]) -> bool:
    for _ in range(100):
        if not pids & set(_mcp_children()):
            return True
        await asyncio.sleep(0.05)
    return False


@pytest.fixture(autouse=True)
async def _isolated(migrated_settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    await clean_chat_tables(migrated_settings)
    for name, value in CANARIES.items():  # must never reach the child
        monkeypatch.setenv(name, value)


def _script(holder: dict[str, str]) -> Any:
    def script(index: int, messages: list[BaseMessage], choice: str) -> list[Any]:
        if index == 0:
            return agent_turn(
                "Looking.",
                tool_calls=[
                    ("list_documents", {"filename_contains": "hand"}),
                    ("search_documents", {"query": "glaciers carve valleys", "top_k": 2}),
                    ("read_pages", {"document_id": holder["doc"], "page_start": 2, "page_end": 2}),
                ],
            )
        cites = [
            CitationRef(block=0, search_result_index=i, start_block_index=0, end_block_index=1)
            for i in range(2)
        ]
        return agent_turn("They carve valleys; moraines mark the old ice edges.", citations=cites)

    return script


async def test_agent_runs_its_tools_through_the_real_stdio_server(
    migrated_settings: Settings, e5_embedder: Embedder
) -> None:
    serve = make_serve(migrated_settings)
    holder: dict[str, str] = {}
    async with serve(
        None,
        agent_model=ScriptedAgentModel(_script(holder)),
        embedder=e5_embedder,
        agent_tool_backend="mcp",
    ) as (app, client):
        agent = app.state.agent_service
        await wait_until(lambda: agent.tool_backend["available"], limit_seconds=90)
        status = (await client.get("/api/v1/llm/status")).json()["agent"]["tool_backend"]
        assert status == {"kind": "mcp", "available": True, "problem": None}

        children = _mcp_children()
        assert len(children) == 1, "exactly one stdio server per app"
        [environment] = children.values()
        for name, value in CANARIES.items():
            assert value.encode() not in environment, f"{name} reached the MCP child"
        assert f"POSTGRES_DB={migrated_settings.postgres_db}".encode() in environment

        holder["doc"] = await ingest_pdf(
            client,
            "Glaciers carve deep valleys over centuries.",
            "Moraines mark former ice edges.",
        )
        conversation_id = await new_conversation(client)
        _, events, _ = await ask_sse(client, conversation_id, "What do glaciers do?", mode="agent")
        messages = await get_messages(client, conversation_id)

    tool_results = sorted(
        (d["step"], d["name"], d["status"]) for n, d in events if n == "tool_result"
    )
    assert [(name, status) for _, name, status in tool_results] == [
        ("list_documents", "ok"),
        ("search_documents", "ok"),
        ("read_pages", "ok"),
    ]
    answer = messages[1]
    assert answer["status"] == "complete"
    assert answer["grounded"] is True
    cited = {(c["document_id"], c["page_start"]) for c in answer["citations"]}
    assert (holder["doc"], 2) in cited, "read_pages evidence keeps its page through MCP"
    assert {doc for doc, _ in cited} == {holder["doc"]}
    assert answer["agent"]["tool_calls"] == 3
    assert await _gone(set(children)), "the stdio child outlived the app"


async def test_cancelled_stdio_call_leaves_the_session_usable_and_exits_cleanly(
    migrated_settings: Settings, e5_embedder: Embedder
) -> None:
    serve = make_serve(migrated_settings)
    async with serve(None, embedder=e5_embedder) as (_, client):
        document_id = await ingest_pdf(client, "Glaciers carve deep valleys.", "Second page.")

    executor = McpToolExecutor.stdio(migrated_settings)
    await executor.start()
    try:
        assert executor.available, executor.problem
        pids = set(_mcp_children())
        assert len(pids) == 1

        # Cancel calls while they are in flight (the child is embedding the query).
        for _ in range(3):
            task = asyncio.create_task(
                executor.execute(
                    SearchDocumentsInput(query="glaciers", document_ids=None, top_k=3),
                    char_budget=4_000,
                    owner_id=TEST_USER_ID,
                )
            )
            await asyncio.sleep(0.002)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

        # The session survives: the next call answers normally from the same child.
        outcome = await executor.execute(
            ReadPagesInput(document_id=uuid.UUID(document_id), page_start=2, page_end=2),
            char_budget=4_000,
            owner_id=TEST_USER_ID,
        )
        assert not outcome.is_error, outcome.content
        assert [p.page for d in outcome.evidence for p in d.passages] == [2]
        assert set(_mcp_children()) == pids, "no respawn, no extra child"
    finally:
        await executor.aclose()
    assert await _gone(pids), "the stdio child outlived aclose()"
