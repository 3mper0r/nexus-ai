"""Tracing facade (M4, ADR 0028): off by default, metadata only, never fatal."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import time
import uuid
from collections.abc import Sequence
from decimal import Decimal
from typing import Any

import pytest
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from nexus_api.llm.pricing import TokenUsage
from nexus_api.observability import (
    NOOP,
    Tracing,
    _metadata_only_mask,
    clean_metadata,
)
from tests.conftest import SettingsFactory

SECRET = "the confidential question about salaries"


def _traced(make_settings: SettingsFactory, **overrides: Any) -> Any:
    # Langfuse shares client resources per public key (spike S4): unique per test.
    values: dict[str, Any] = {
        "tracing_enabled": True,
        "langfuse_public_key": f"pk-lf-test-{uuid.uuid4().hex[:8]}",
        "langfuse_secret_key": "sk-lf-test",
        "langfuse_base_url": "http://127.0.0.1:9",  # nothing listens: never reached
    }
    values.update(overrides)
    return make_settings(**values)


def _attributes(exporter: InMemorySpanExporter) -> dict[str, dict[str, Any]]:
    return {span.name: dict(span.attributes or {}) for span in exporter.get_finished_spans()}


def test_clean_metadata_keeps_short_scalars_only() -> None:
    cleaned = clean_metadata(
        {
            "hits": 3,
            "score": 0.5,
            "ok": True,
            "none": None,
            "model": "claude-sonnet-5-5",
            "cost": Decimal("0.0012"),
            "pages": [1, 2, 3],
            "question": "x" * 101,
            "nested": {"text": "passage"},
            "long_list": list(range(51)),
            "mixed": [1, {"a": 1}],
        }
    )
    assert cleaned == {
        "hits": 3,
        "score": 0.5,
        "ok": True,
        "none": None,
        "model": "claude-sonnet-5-5",
        "cost": 0.0012,
        "pages": [1, 2, 3],
    }


def test_mask_backstop_drops_anything_that_is_not_clean_metadata() -> None:
    assert _metadata_only_mask(data={"hits": 2}) == {"hits": 2}
    assert _metadata_only_mask(data=SECRET) is None
    assert _metadata_only_mask(data={"answer": "y" * 500}) is None
    assert _metadata_only_mask(data=[{"role": "user", "content": SECRET}]) is None


def test_disabled_by_default_returns_the_noop(make_settings: SettingsFactory) -> None:
    tracing = Tracing(make_settings())
    assert not tracing.enabled
    root = tracing.start("chat.answer", kind="chain")
    assert root is NOOP
    assert root.child("retrieval") is NOOP
    assert root.generation("claude", model="m") is NOOP
    root.content(input=SECRET)
    root.usage(TokenUsage(output=1), 0.1)
    root.end("ok")
    assert tracing.status() == {
        "enabled": False,
        "requested": False,
        "content": False,
        "sample_rate": 1.0,
        "target": None,
        "problem": None,
    }


def test_enabled_without_keys_stays_off_and_says_why(make_settings: SettingsFactory) -> None:
    tracing = Tracing(make_settings(tracing_enabled=True, langfuse_public_key="pk-lf-x"))
    assert not tracing.enabled
    status = tracing.status()
    assert status["requested"] is True
    assert "LANGFUSE_SECRET_KEY" in status["problem"]
    assert status["target"] == "http://127.0.0.1:3100"


def test_an_untraced_process_never_imports_the_sdk() -> None:
    code = (
        "import sys\n"
        "from nexus_api.main import create_app\n"
        "from nexus_api.observability import Tracing\n"
        "from nexus_api.core.config import Settings\n"
        "Tracing(Settings(postgres_password='x', tracing_enabled=False))\n"
        "print('langfuse' in sys.modules)\n"
    )
    out = subprocess.run(  # noqa: S603 - fixed interpreter and code
        [sys.executable, "-c", code], capture_output=True, text=True, check=True, timeout=60
    )
    assert out.stdout.strip() == "False"


def test_span_tree_usage_and_no_content_by_default(make_settings: SettingsFactory) -> None:
    exporter = InMemorySpanExporter()
    tracing = Tracing(_traced(make_settings), span_exporter=exporter)
    assert tracing.enabled

    root = tracing.start("chat.answer", kind="chain", question_chars=len(SECRET))
    root.content(input=SECRET)
    with root.child("retrieval", kind="retriever") as retrieval:
        retrieval.update(hits=2, pages=[1, 4], passage=SECRET * 3)
    generation = root.generation("claude", model="claude-sonnet-5-5")
    generation.usage(
        TokenUsage(input_uncached=100, cache_creation=10, cache_read=50, output=20),
        Decimal("0.0042"),
    )
    generation.content(output="the secret answer")
    generation.end("complete")
    root.end("complete")
    tracing.flush()

    spans = exporter.get_finished_spans()
    by_name = {span.name: span for span in spans}
    assert set(by_name) == {"chat.answer", "retrieval", "claude"}
    root_span = by_name["chat.answer"]
    for child in ("retrieval", "claude"):
        parent = by_name[child].parent
        assert parent is not None
        assert parent.span_id == root_span.context.span_id
    assert len({span.context.trace_id for span in spans}) == 1

    attrs = _attributes(exporter)
    claude = attrs["claude"]
    assert claude["langfuse.observation.type"] == "generation"
    assert claude["langfuse.observation.model.name"] == "claude-sonnet-5-5"
    assert json.loads(claude["langfuse.observation.usage_details"]) == {
        "input": 100,
        "cache_creation_input_tokens": 10,
        "cache_read_input_tokens": 50,
        "output": 20,
    }
    assert json.loads(claude["langfuse.observation.cost_details"]) == {"total": 0.0042}
    retrieval_meta = attrs["retrieval"]
    assert retrieval_meta["langfuse.observation.metadata.hits"] == "2"
    assert "langfuse.observation.metadata.passage" not in retrieval_meta

    everything = json.dumps({name: {k: str(v) for k, v in a.items()} for name, a in attrs.items()})
    assert "secret" not in everything.lower()
    assert "confidential" not in everything
    assert not any(k.endswith((".input", ".output")) for a in attrs.values() for k in a)


def test_content_is_exported_only_when_enabled(make_settings: SettingsFactory) -> None:
    exporter = InMemorySpanExporter()
    tracing = Tracing(_traced(make_settings, trace_content=True), span_exporter=exporter)
    root = tracing.start("chat.answer")
    root.content(input=SECRET, output="an answer")
    root.end()
    tracing.flush()
    attrs = _attributes(exporter)["chat.answer"]
    assert SECRET in attrs["langfuse.observation.input"]
    assert "an answer" in attrs["langfuse.observation.output"]
    assert tracing.status()["content"] is True


def test_status_and_errors_mark_the_level(make_settings: SettingsFactory) -> None:
    exporter = InMemorySpanExporter()
    tracing = Tracing(_traced(make_settings), span_exporter=exporter)
    root = tracing.start("agent.answer", kind="agent")
    with pytest.raises(RuntimeError), root.child("tool.search_documents", kind="tool"):
        raise RuntimeError("boom")
    with pytest.raises(asyncio.CancelledError), root.child("tool.read_pages", kind="tool"):
        raise asyncio.CancelledError
    root.end("failed", error="llm_timeout")
    root.end("ok")  # ignored: already ended
    tracing.flush()
    attrs = _attributes(exporter)
    assert attrs["tool.search_documents"]["langfuse.observation.level"] == "ERROR"
    assert attrs["tool.search_documents"]["langfuse.observation.status_message"] == ("RuntimeError")
    assert attrs["tool.read_pages"]["langfuse.observation.level"] == "WARNING"
    assert attrs["agent.answer"]["langfuse.observation.status_message"] == "llm_timeout"
    assert json.loads(attrs["agent.answer"]["langfuse.observation.metadata.status"]) == "failed"


class _FailingExporter(SpanExporter):
    calls = 0

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        _FailingExporter.calls += 1
        raise RuntimeError("collector down")

    def shutdown(self) -> None:
        pass


def test_a_failing_exporter_never_raises(make_settings: SettingsFactory) -> None:
    tracing = Tracing(_traced(make_settings), span_exporter=_FailingExporter())
    root = tracing.start("chat.answer")
    root.child("retrieval").end()
    root.end()
    tracing.flush()  # the exporter raises inside the batch processor: swallowed
    assert _FailingExporter.calls >= 1
    asyncio.run(tracing.shutdown())


def test_a_broken_sdk_call_is_swallowed(make_settings: SettingsFactory) -> None:
    tracing = Tracing(_traced(make_settings), span_exporter=InMemorySpanExporter())
    root = tracing.start("chat.answer")

    class Broken:
        def __getattr__(self, name: str) -> Any:
            raise RuntimeError("sdk bug")

    root._raw = Broken()  # type: ignore[attr-defined]
    assert root.child("retrieval") is NOOP
    root.update(hits=1)
    root.usage(TokenUsage(output=1), 0.1)
    root.end("ok")


class _SlowExporter(SpanExporter):
    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        time.sleep(3)
        return SpanExportResult.SUCCESS

    def shutdown(self) -> None:
        pass


async def test_shutdown_is_bounded_when_the_collector_is_unreachable(
    make_settings: SettingsFactory,
) -> None:
    # Against an unreachable collector, flush blocks ~6 s (spike S4). A slow exporter
    # stands in for it (the real one would keep logging retries after the test).
    tracing = Tracing(_traced(make_settings), span_exporter=_SlowExporter())
    for _ in range(5):
        tracing.start("chat.answer").end()
    started = time.perf_counter()
    await tracing.shutdown(wait_s=0.5)
    assert time.perf_counter() - started < 1.5
    assert not tracing.enabled


def test_normal_endings_keep_the_default_level(make_settings: SettingsFactory) -> None:
    exporter = InMemorySpanExporter()
    tracing = Tracing(_traced(make_settings), span_exporter=exporter)
    for status in ("ok", "complete", "no_context", "truncated"):
        tracing.start(f"answer.{status}").end(status)
    tracing.flush()
    levels = {
        name: attrs.get("langfuse.observation.level")
        for name, attrs in _attributes(exporter).items()
    }
    assert levels == {
        "answer.ok": None,
        "answer.complete": None,
        "answer.no_context": None,
        "answer.truncated": "WARNING",
    }


def test_traces_carry_the_opaque_user_id_never_the_email(make_settings: SettingsFactory) -> None:
    """M5 audit: the plan promised per-account trace filtering; the id comes from the
    structlog context bound by the session check."""
    import structlog

    exporter = InMemorySpanExporter()
    tracing = Tracing(_traced(make_settings), span_exporter=exporter)
    user_id = str(uuid.uuid4())
    structlog.contextvars.bind_contextvars(user_id=user_id)
    try:
        tracing.start("chat.answer").end()
    finally:
        structlog.contextvars.unbind_contextvars("user_id")
    tracing.flush()
    attrs = _attributes(exporter)["chat.answer"]
    assert json.loads(attrs["langfuse.observation.metadata.user_id"]) == user_id
    assert "@" not in json.dumps(attrs)
