"""App factory for browser end-to-end checks without an Anthropic API key.

Everything is real (FastAPI, PostgreSQL, the embedding model, retrieval, citations,
SSE, persistence) except the answer generator, which streams a scripted Markdown
answer citing the first retrieved passages, at a token-like pace, so the UI's
streaming, citation chips, sources list, Stop button and Markdown rendering can be
exercised in a browser.

Run: ``uv run --env-file ../../.env uvicorn tests.e2e.demo_app:create_demo_app --factory``
Test infrastructure only; never used by the application.
"""

from __future__ import annotations

import asyncio
import os
import re
import uuid
from collections.abc import AsyncIterator, Sequence
from typing import Any

from fastapi import FastAPI
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage

from nexus_api.agent.model import ModelTurn
from nexus_api.core.config import Settings
from nexus_api.extraction import ExtractedFact, ExtractionOutput, ExtractorReply
from nexus_api.llm.generator import (
    CitationRef,
    Completed,
    GenerationEvent,
    GenerationRequest,
    TextDelta,
)
from nexus_api.llm.pricing import TokenUsage
from nexus_api.main import create_app

ANSWER_PARTS = [
    ("## Summary\n\nThe handbook answers this directly. ", None),
    ("Customer data is kept for a limited period.", (0, 0)),
    (
        "\n\n| Topic | Rule |\n|---|---|\n"
        "| Retention | Three years |\n| Deletion | Automatic |\n\n",
        None,
    ),
    ("Steps:\n\n1. Check the retention period.\n2. Delete expired records.\n\n", None),
    (
        "Example query:\n\n```sql\nSELECT * FROM customers\n"
        "WHERE ended < now() - interval '3 years';\n```\n\n",
        None,
    ),
    ("<script>alert('x')</script>Raw HTML from a model is never rendered. ", None),
    ("A second passage supports the deletion rule.", (0, 1)),
]


class DemoGenerator:
    def __init__(self, delay: float = 0.03) -> None:
        self.delay = delay

    async def stream(self, request: GenerationRequest) -> AsyncIterator[GenerationEvent]:
        await asyncio.sleep(0.4)  # "thinking"
        for block, (text, cite) in enumerate(ANSWER_PARTS):
            if cite is not None and request.sources:
                result, passage = cite
                passages = len(request.sources[min(result, len(request.sources) - 1)].passages)
                yield CitationRef(
                    block=block,
                    search_result_index=min(result, len(request.sources) - 1),
                    start_block_index=min(passage, passages - 1),
                    end_block_index=min(passage, passages - 1) + 1,
                )
            for word in text.split(" "):
                yield TextDelta(text=word + " ", block=block)
                await asyncio.sleep(self.delay)
        yield Completed(
            stop_reason="end_turn",
            usage=TokenUsage(input_uncached=1800, cache_creation=0, cache_read=740, output=210),
            model="claude-sonnet-5-5",
        )


class DemoAgentModel:
    """Scripted agent (M3): a note and two tool calls, then a cited, streamed answer.

    The tools are real (PostgreSQL, embeddings); only the model is scripted. The final
    answer cites the first two search results the tools returned.
    """

    model_name = "claude-sonnet-5-5"

    def __init__(self, delay: float = 0.05) -> None:
        self.delay = delay

    async def stream(
        self, messages: Sequence[BaseMessage], *, tool_choice: str
    ) -> AsyncIterator[TextDelta | CitationRef | ModelTurn]:
        await asyncio.sleep(0.5)
        question = str(messages[-1].content)[:200]
        usage = TokenUsage(input_uncached=900, cache_creation=0, cache_read=1715, output=120)
        tool_results = sum(1 for m in messages if isinstance(m, ToolMessage))
        if tool_results == 0 and tool_choice == "auto":
            note = "I'll list the documents and search them."
            for word in note.split(" "):
                yield TextDelta(text=word + " ", block=0)
                await asyncio.sleep(self.delay)
            calls: list[dict[str, Any]] = [
                {
                    "name": "list_documents",
                    "args": {"filename_contains": None},
                    "id": f"toolu_{uuid.uuid4().hex[:12]}",
                    "type": "tool_call",
                },
                {
                    "name": "search_documents",
                    "args": {"query": question, "document_ids": None, "top_k": 4},
                    "id": f"toolu_{uuid.uuid4().hex[:12]}",
                    "type": "tool_call",
                },
            ]
            content: list[str | dict[str, Any]] = [{"type": "text", "text": note}]
            content += [
                {"type": "tool_use", "id": c["id"], "name": c["name"], "input": c["args"]}
                for c in calls
            ]
            yield ModelTurn(
                AIMessage(content=content, tool_calls=calls), usage, "tool_use", self.model_name
            )
            return
        parts = [
            ("## Findings\n\nThe documents answer this in two places. ", None),
            ("The first passage states the main rule.", 0),
            ("\n\n| Source | Point |\n|---|---|\n| First result | Main rule |\n\n", None),
            ("A second passage adds a detail.", 1),
        ]
        searched = sum(
            1 for m in messages if isinstance(m, ToolMessage) and isinstance(m.content, list)
        )
        for block, (text, cite) in enumerate(parts):
            if cite is not None and searched:
                yield CitationRef(
                    block=block, search_result_index=0, start_block_index=0, end_block_index=1
                )
            for word in text.split(" "):
                yield TextDelta(text=word + " ", block=block)
                await asyncio.sleep(self.delay)
        text = "".join(t for t, _ in parts)
        yield ModelTurn(
            AIMessage(content=[{"type": "text", "text": text}]), usage, "end_turn", self.model_name
        )


class DemoExtractor:
    """Scripted extraction: one fact per page tag found, plus one on a page never sent
    (which the API must drop)."""

    model_name = "claude-sonnet-5-5"

    async def extract(self, system: str, document: str) -> ExtractorReply:
        await asyncio.sleep(0.8)
        pages = [int(p) for p in re.findall(r'<page number="(\d+)">', document)][:5]
        facts = [ExtractedFact(fact=f"A key fact stated on page {p}.", page=p) for p in pages]
        facts.append(ExtractedFact(fact="A fact on a page that was never sent.", page=9999))
        return ExtractorReply(
            ExtractionOutput(facts=facts),
            TokenUsage(input_uncached=1200, output=90),
            "end_turn",
            self.model_name,
        )


def create_demo_app() -> FastAPI:
    """Real authentication and ownership (M5): the browser signs up and in for real.
    ``NEXUS_DEMO_FAKE_EMBEDDER=1`` uses the deterministic hash embedder (browser tests
    in CI, no model download); otherwise the real model loads as in production."""
    embedder = None
    if os.environ.get("NEXUS_DEMO_FAKE_EMBEDDER") == "1":
        from tests.fakes import HashEmbedder

        embedder = HashEmbedder()
    return create_app(
        Settings(),
        embedder=embedder,
        # NEXUS_DEMO_DELAY_S slows the answer (seconds per word) for interruption tests.
        answer_generator=DemoGenerator(delay=float(os.environ.get("NEXUS_DEMO_DELAY_S", "0.03"))),
        agent_model=DemoAgentModel(),
        extractor=DemoExtractor(),
    )
