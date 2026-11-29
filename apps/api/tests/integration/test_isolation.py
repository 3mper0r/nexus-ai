"""Adversarial isolation between two independent users (M5, ADR 0032).

Real sessions and CSRF (no test-user override), real PostgreSQL, scripted models.
User B knows every id of user A and tries every path: documents, dedup, search and the
vector query, extraction, conversations and history, RAG and agent answers, the agent's
tools (list, search, read_pages with A's id), citations and spend. Every attempt must
behave exactly as if A's data did not exist.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import httpx
import pytest
from langchain_core.messages import BaseMessage

from nexus_api.core.config import Settings
from nexus_api.evaluation.pdf import make_pdf
from nexus_api.extraction import ExtractedFact, ExtractionOutput, ExtractorReply
from nexus_api.llm.generator import CitationRef
from nexus_api.llm.pricing import TokenUsage
from nexus_api.main import create_app
from tests.conftest import ClientFactory
from tests.fakes import (
    HashEmbedder,
    ScriptedAgentModel,
    ScriptedExtractor,
    ScriptedGenerator,
    agent_turn,
    cited_answer,
)
from tests.integration.harness import clean_chat_tables, parse_sse
from tests.integration.test_auth import API, auth_headers, register

pytestmark = pytest.mark.integration

SECRET_TEXT = "Project Halcyon launches on 3 March with a budget of 4.2 million."


@dataclass
class World:
    client: httpx.AsyncClient
    a: dict[str, Any]
    b: dict[str, Any]
    a_doc: str
    a_conversation: str
    generator: ScriptedGenerator
    extractor: ScriptedExtractor
    holder: dict[str, str]


def _agent_script(holder: dict[str, str]) -> Any:
    """B's agent tries every tool on A's data, then cites whatever it got."""

    def script(index: int, messages: list[BaseMessage], choice: str) -> list[Any]:
        if index == 0:
            return agent_turn(
                "Looking.",
                tool_calls=[
                    ("list_documents", {"filename_contains": None}),
                    ("search_documents", {"query": "Project Halcyon budget", "top_k": 5}),
                    (
                        "read_pages",
                        {"document_id": holder["a_doc"], "page_start": 1, "page_end": 1},
                    ),
                ],
            )
        cites = [
            CitationRef(block=0, search_result_index=0, start_block_index=0, end_block_index=1)
        ]
        return agent_turn("Here is what I found.", citations=cites)

    return script


async def _upload(
    client: httpx.AsyncClient, session: dict[str, Any], *pages: str
) -> httpx.Response:
    data = make_pdf([[p] for p in pages])
    return await client.post(
        f"{API}/documents",
        files={"file": ("plan.pdf", data, "application/pdf")},
        headers=auth_headers(session),
    )


async def _ready(client: httpx.AsyncClient, session: dict[str, Any], document_id: str) -> None:
    async with asyncio.timeout(15):
        while True:
            body = (
                await client.get(f"{API}/documents/{document_id}", headers=auth_headers(session))
            ).json()
            if body["status"] == "ready":
                return
            await asyncio.sleep(0.02)


async def _ask(
    client: httpx.AsyncClient, session: dict[str, Any], conversation: str, **body: Any
) -> httpx.Response:
    return await client.post(
        f"{API}/conversations/{conversation}/messages",
        json={"content": "What is the Halcyon budget?", **body},
        headers=auth_headers(session),
    )


@pytest.fixture
async def world(migrated_settings: Settings, client_for: ClientFactory) -> AsyncIterator[World]:
    await clean_chat_tables(migrated_settings)
    holder: dict[str, str] = {}
    generator = ScriptedGenerator(cited_answer)
    extractor = ScriptedExtractor(
        ExtractorReply(
            output=ExtractionOutput(facts=[ExtractedFact(fact="Launch 3 March.", page=1)]),
            usage=TokenUsage(input_uncached=100, output=10),
            stop_reason="end_turn",
            model="claude-sonnet-5-5",
        )
    )
    app = create_app(
        migrated_settings,
        embedder=HashEmbedder(),
        answer_generator=generator,
        agent_model=ScriptedAgentModel(_agent_script(holder)),
        extractor=extractor,
    )
    async with client_for(app, auth=False) as client:
        a, b = await register(client), await register(client)
        upload = await _upload(client, a, SECRET_TEXT)
        assert upload.status_code == 202
        a_doc = upload.json()["id"]
        holder["a_doc"] = a_doc
        await _ready(client, a, a_doc)
        conversation = (
            await client.post(f"{API}/conversations", json={}, headers=auth_headers(a))
        ).json()["id"]
        answered = await _ask(client, a, conversation)
        assert answered.status_code == 200
        yield World(client, a, b, a_doc, conversation, generator, extractor, holder)
    await clean_chat_tables(migrated_settings)


async def test_documents_are_invisible_to_other_users(world: World) -> None:
    c, a, b = world.client, world.a, world.b
    url = f"{API}/documents/{world.a_doc}"
    assert (await c.get(url, headers=auth_headers(b))).status_code == 404
    deleted = await c.delete(url, headers=auth_headers(b))
    assert deleted.status_code == 404
    assert (await c.get(url, headers=auth_headers(a))).status_code == 200, "A's document survives"
    listed = (await c.get(f"{API}/documents", headers=auth_headers(b))).json()
    assert listed["items"] == []


async def test_extraction_of_another_users_document_is_a_404_and_sends_nothing(
    world: World,
) -> None:
    response = await world.client.post(
        f"{API}/documents/{world.a_doc}/extract", json={}, headers=auth_headers(world.b)
    )
    assert response.status_code == 404
    assert world.extractor.documents == [], "A's text must never reach the model for B"


async def test_dedup_never_returns_another_users_document(world: World) -> None:
    again = await _upload(world.client, world.b, SECRET_TEXT)
    assert again.status_code == 202, "B gets a new document, not A's (dedup is per owner)"
    assert again.json()["id"] != world.a_doc
    own_again = await _upload(world.client, world.a, SECRET_TEXT)
    assert own_again.status_code == 200, "A's own duplicate is still deduplicated"
    assert own_again.json()["id"] == world.a_doc


async def test_search_and_the_vector_query_are_scoped(world: World) -> None:
    c, b = world.client, world.b
    for body in (
        {"query": "Project Halcyon budget", "top_k": 5},
        {"query": "Project Halcyon budget", "top_k": 5, "document_ids": [world.a_doc]},
    ):
        response = await c.post(f"{API}/search", json=body, headers=auth_headers(b))
        assert response.status_code == 200
        assert response.json()["results"] == []
    mine = await c.post(
        f"{API}/search", json={"query": "Project Halcyon budget"}, headers=auth_headers(world.a)
    )
    assert mine.json()["results"], "the owner still finds it"


async def test_conversations_history_and_answers_are_scoped(world: World) -> None:
    c, b = world.client, world.b
    url = f"{API}/conversations/{world.a_conversation}"
    assert (await c.get(url, headers=auth_headers(b))).status_code == 404
    assert (await c.delete(url, headers=auth_headers(b))).status_code == 404
    for mode in ("rag", "agent"):
        posted = await _ask(c, b, world.a_conversation, mode=mode)
        assert posted.status_code == 404, mode
    assert (await c.get(f"{API}/conversations", headers=auth_headers(b))).json() == []
    detail = (await c.get(url, headers=auth_headers(world.a))).json()
    assert len(detail["messages"]) == 2, "A's history is untouched"


async def test_rag_answers_never_retrieve_or_cite_another_users_passages(world: World) -> None:
    c, b = world.client, world.b
    mine = (await c.post(f"{API}/conversations", json={}, headers=auth_headers(b))).json()["id"]
    sent_before = len(world.generator.requests)
    response = await _ask(c, b, mine, document_ids=[world.a_doc])
    events = parse_sse(response.text.splitlines())
    done = next(d for n, d in events if n in ("done", "error"))
    assert not [d for n, d in events if n == "citation"]
    assert done.get("status") == "no_context"
    assert len(world.generator.requests) == sent_before, "nothing of A's was sent for B"


async def test_agent_tools_cannot_reach_another_users_documents(world: World) -> None:
    c, b = world.client, world.b
    mine = (await c.post(f"{API}/conversations", json={}, headers=auth_headers(b))).json()["id"]
    response = await _ask(c, b, mine, mode="agent")
    events = parse_sse(response.text.splitlines())
    results = {d["name"]: d for n, d in events if n == "tool_result"}
    assert results["list_documents"]["summary"]["count"] == 0
    assert results["search_documents"]["summary"]["hits"] == 0
    assert results["read_pages"]["status"] == "error"
    assert results["read_pages"]["summary"] == {"error": "document_not_found"}
    assert not [d for n, d in events if n == "citation"]
    assert SECRET_TEXT not in response.text


async def test_identity_cannot_be_chosen_by_the_request(world: World) -> None:
    """A smuggled owner field is ignored: the session decides."""
    c = world.client
    created = await c.post(
        f"{API}/conversations",
        json={"title": "mine", "owner_id": world.a["user"]["id"]},
        headers=auth_headers(world.b),
    )
    assert created.status_code == 201
    a_list = (await c.get(f"{API}/conversations", headers=auth_headers(world.a))).json()
    assert created.json()["id"] not in [x["id"] for x in a_list]


async def test_spend_is_reported_per_user(world: World) -> None:
    a_status = (await world.client.get(f"{API}/llm/status", headers=auth_headers(world.a))).json()
    b_status = (await world.client.get(f"{API}/llm/status", headers=auth_headers(world.b))).json()
    assert a_status["user"]["spent_today_usd"] > 0
    assert b_status["user"]["spent_today_usd"] == 0
    assert b_status["user"]["daily_budget_usd"] == 0.5


async def test_messages_never_leak_through_the_citation_snapshot(world: World) -> None:
    detail = (
        await world.client.get(
            f"{API}/conversations/{world.a_conversation}", headers=auth_headers(world.a)
        )
    ).json()
    citations = detail["messages"][1]["citations"]
    assert citations, "A's own answer cites A's document"
    assert all(c["document_id"] == world.a_doc for c in citations)
    assert json.dumps(citations).count(SECRET_TEXT[:20]) >= 1
    _ = uuid  # ids above are strings from the API


async def test_concurrent_identical_uploads_by_two_users_create_one_document_each(
    world: World,
) -> None:
    """Dedup is per owner even under a race: each user ends with exactly one document."""
    content = "Concurrent race page: the quarterly figure is 17."
    uploads = await asyncio.gather(
        *(_upload(world.client, user, content) for user in (world.a, world.b, world.a, world.b))
    )
    assert all(u.status_code in (200, 202) for u in uploads), [u.status_code for u in uploads]
    a_ids = {uploads[0].json()["id"], uploads[2].json()["id"]}
    b_ids = {uploads[1].json()["id"], uploads[3].json()["id"]}
    assert len(a_ids) == 1, "one document per owner"
    assert len(b_ids) == 1
    assert a_ids.isdisjoint(b_ids), "never another user's document"
