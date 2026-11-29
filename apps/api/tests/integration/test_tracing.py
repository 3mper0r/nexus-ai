"""Tracing through real requests (M4, ADR 0028): span trees for chat, agent and
extraction, no content by default, and a broken exporter never affects answers."""

from __future__ import annotations

import json
import uuid
from collections.abc import Sequence
from typing import Any

import pytest
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic import SecretStr

from nexus_api.core.config import Settings
from nexus_api.extraction import ExtractedFact, ExtractionOutput, ExtractorReply
from nexus_api.llm.generator import CitationRef
from nexus_api.llm.pricing import TokenUsage
from nexus_api.observability import Tracing
from tests.fakes import ScriptedAgentModel, ScriptedExtractor, ScriptedGenerator, agent_turn
from tests.fakes import cited_answer as scripted_answer
from tests.integration.harness import (
    Serve,
    ask_sse,
    clean_chat_tables,
    ingest_pdf,
    make_serve,
    new_conversation,
)

pytestmark = pytest.mark.integration

QUESTION = "Which confidential retention period applies to invoices?"
PAGE_TEXT = "Invoices are retained for exactly eleven years in the vault."


@pytest.fixture(autouse=True)
async def _clean(migrated_settings: Settings) -> None:
    await clean_chat_tables(migrated_settings)


@pytest.fixture
def serve(migrated_settings: Settings) -> Serve:
    return make_serve(migrated_settings)


def _tracing(settings: Settings, exporter: SpanExporter, *, content: bool = False) -> Tracing:
    traced = settings.model_copy(
        update={
            "tracing_enabled": True,
            # Unique per test: Langfuse shares client resources per public key (spike S4).
            "langfuse_public_key": f"pk-lf-it-{uuid.uuid4().hex[:8]}",
            "langfuse_secret_key": SecretStr("sk-lf-it"),  # model_copy skips validation
            "langfuse_base_url": "http://127.0.0.1:9",
            "trace_content": content,
        }
    )
    tracing = Tracing(traced, span_exporter=exporter)
    assert tracing.enabled
    return tracing


def _tree(spans: Sequence[ReadableSpan]) -> dict[str, Any]:
    by_id = {span.context.span_id: span for span in spans}

    def parent_name(span: ReadableSpan) -> str | None:
        if span.parent is None:
            return None
        parent = by_id.get(span.parent.span_id)
        return parent.name if parent else "?"

    return {
        "edges": sorted((parent_name(s) or "-", s.name) for s in spans),
        "traces": len({s.context.trace_id for s in spans}),
    }


def _meta(span: ReadableSpan, key: str) -> Any:
    value = (span.attributes or {}).get(f"langfuse.observation.metadata.{key}")
    return json.loads(str(value)) if value is not None else None


def _dump(spans: Sequence[ReadableSpan]) -> str:
    return json.dumps([{k: str(v) for k, v in (s.attributes or {}).items()} for s in spans])


def _only(spans: Sequence[ReadableSpan], name: str) -> ReadableSpan:
    matches = [s for s in spans if s.name == name]
    assert len(matches) == 1, [s.name for s in spans]
    return matches[0]


async def test_rag_answer_trace_is_metadata_only(serve: Serve, migrated_settings: Settings) -> None:
    exporter = InMemorySpanExporter()
    tracing = _tracing(migrated_settings, exporter)
    async with serve(ScriptedGenerator(scripted_answer), tracing=tracing) as (_, client):
        await ingest_pdf(client, PAGE_TEXT)
        conversation_id = await new_conversation(client)
        status_code, events, _ = await ask_sse(client, conversation_id, QUESTION)
        status = (await client.get("/api/v1/llm/status")).json()["tracing"]
    tracing.flush()
    spans = exporter.get_finished_spans()

    assert status_code == 200
    assert events[-1][0] == "done"
    assert status["enabled"] is True
    assert status["content"] is False
    assert _tree(spans) == {
        "edges": [("-", "chat.answer"), ("chat.answer", "claude"), ("chat.answer", "retrieval")],
        "traces": 1,
    }
    root = _only(spans, "chat.answer")
    assert _meta(root, "status") == "complete"
    assert _meta(root, "grounded") is True
    assert _meta(root, "citations") == 1
    assert _meta(root, "question_chars") == len(QUESTION)
    assert isinstance(_meta(root, "request_id"), str)
    retrieval = _only(spans, "retrieval")
    assert _meta(retrieval, "documents") == 1
    assert _meta(retrieval, "pages") == [1, 2]  # ingest_pdf appends a marker page
    claude = _only(spans, "claude")
    usage = json.loads(str((claude.attributes or {})["langfuse.observation.usage_details"]))
    assert usage["output"] == 120
    assert usage["cache_read_input_tokens"] == 700

    dumped = _dump(spans)
    for text in ("confidential", "eleven years", "Here is the answer"):
        assert text not in dumped, text


async def test_content_is_traced_only_when_enabled(
    serve: Serve, migrated_settings: Settings
) -> None:
    exporter = InMemorySpanExporter()
    tracing = _tracing(migrated_settings, exporter, content=True)
    async with serve(ScriptedGenerator(scripted_answer), tracing=tracing) as (_, client):
        await ingest_pdf(client, PAGE_TEXT)
        await ask_sse(client, await new_conversation(client), QUESTION)
    tracing.flush()
    root = _only(exporter.get_finished_spans(), "chat.answer")
    attrs = root.attributes or {}
    assert QUESTION in str(attrs["langfuse.observation.input"])
    assert "Here is the answer" in str(attrs["langfuse.observation.output"])


async def test_agent_trace_has_one_generation_per_call_and_one_span_per_tool(
    serve: Serve, migrated_settings: Settings
) -> None:
    def script(index: int, messages: Any, choice: str) -> list[Any]:
        if index == 0:
            return agent_turn(
                "Searching.",
                tool_calls=[
                    ("search_documents", {"query": "invoice retention", "top_k": 3}),
                    ("no_such_tool", {"x": 1}),
                ],
            )
        cite = CitationRef(block=0, search_result_index=0, start_block_index=0, end_block_index=1)
        return agent_turn("Eleven years.", citations=[cite])

    exporter = InMemorySpanExporter()
    tracing = _tracing(migrated_settings, exporter)
    async with serve(None, agent_model=ScriptedAgentModel(script), tracing=tracing) as (_, client):
        await ingest_pdf(client, PAGE_TEXT)
        _, events, _ = await ask_sse(client, await new_conversation(client), QUESTION, mode="agent")
    tracing.flush()
    spans = exporter.get_finished_spans()

    assert events[-1][0] == "done"
    assert _tree(spans) == {
        "edges": [
            ("-", "agent.answer"),
            ("agent.answer", "claude"),
            ("agent.answer", "claude"),
            ("agent.answer", "tool.invalid"),
            ("agent.answer", "tool.search_documents"),
        ],
        "traces": 1,
    }
    root = _only(spans, "agent.answer")
    assert _meta(root, "model_calls") == 2
    assert _meta(root, "tool_calls") == 2
    assert _meta(root, "tool_backend") == "direct"
    assert _meta(root, "run_status") == "complete"
    assert _meta(root, "limit_max_model_calls") is not None
    search = _only(spans, "tool.search_documents")
    assert _meta(search, "status") == "ok"
    assert _meta(search, "result_chars") > 0
    invalid = _only(spans, "tool.invalid")
    assert _meta(invalid, "status") == "error"
    first, second = sorted(
        (s for s in spans if s.name == "claude"), key=lambda s: s.start_time or 0
    )
    assert _meta(first, "tools") == ["search_documents", "no_such_tool"]
    assert _meta(second, "final") is False
    dumped = _dump(spans)
    for text in ("confidential", "eleven years", "invoice retention", "Eleven years."):
        assert text not in dumped, text


async def test_extraction_trace(serve: Serve, migrated_settings: Settings) -> None:
    reply = ExtractorReply(
        output=ExtractionOutput(facts=[ExtractedFact(fact="Invoices: eleven years.", page=1)]),
        usage=TokenUsage(input_uncached=900, output=80),
        stop_reason="end_turn",
        model="claude-sonnet-5-5",
    )
    exporter = InMemorySpanExporter()
    tracing = _tracing(migrated_settings, exporter)
    async with serve(None, extractor=ScriptedExtractor(reply), tracing=tracing) as (_, client):
        document_id = await ingest_pdf(client, PAGE_TEXT)
        response = await client.post(
            f"/api/v1/documents/{document_id}/extract", json={"focus": "confidential retention"}
        )
    tracing.flush()
    spans = exporter.get_finished_spans()

    assert response.status_code == 200
    assert _tree(spans)["edges"] == [("-", "document.extract"), ("document.extract", "claude")]
    root = _only(spans, "document.extract")
    assert _meta(root, "facts") == 1
    assert _meta(root, "status") == "ok"
    assert "eleven years" not in _dump(spans)
    assert "confidential" not in _dump(spans)


class _BrokenExporter(SpanExporter):
    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        raise RuntimeError("collector down")

    def shutdown(self) -> None:
        pass


async def test_a_broken_exporter_never_affects_answers(
    serve: Serve, migrated_settings: Settings
) -> None:
    tracing = _tracing(migrated_settings, _BrokenExporter())
    async with serve(ScriptedGenerator(scripted_answer), tracing=tracing) as (_, client):
        await ingest_pdf(client, PAGE_TEXT)
        conversation_id = await new_conversation(client)
        for _ in range(2):
            status_code, events, _ = await ask_sse(client, conversation_id, QUESTION)
            tracing.flush()  # export raises inside the processor: swallowed
            assert status_code == 200
            assert events[-1][0] == "done"
            assert events[-1][1]["status"] == "complete"
