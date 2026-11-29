"""Tracing at our own boundaries (M4, ADR 0028).

Services create observations explicitly: a root per request (chat answer, agent run,
extraction), with children for retrieval, each model call (a Langfuse *generation*
with tokens and cost) and each tool call. Parents are passed explicitly, not through
an implicit "current span": a streamed answer is prepared in the request handler and
generated in the SSE task, and the agent graph runs in a task of its own.

Guarantees:
* **Off by default.** Without ``TRACING_ENABLED=true`` and both Langfuse keys, every
  observation is ``NOOP``. Langfuse is not imported, nothing is sent, no thread starts.
* **Metadata only by default.** Callers pass content (question, passages, answer, tool
  arguments) only through ``Observation.content()``, which does nothing unless
  ``TRACE_CONTENT=true``. Metadata is reduced to short scalars by ``clean_metadata``.
  The Langfuse ``mask`` hook is a backstop: with content off, it drops any value that
  is not clean metadata.
* **Never fatal.** Every Langfuse call is guarded; errors are logged once and
  swallowed. Export is asynchronous (batch processor thread); nothing is flushed on the
  request path; shutdown flushes with a bounded wait (an unreachable collector would
  otherwise block for ~6 s, spike S4).
* **Isolated.** Langfuse gets its own ``TracerProvider``, so the global OpenTelemetry
  provider is not touched.
"""

from __future__ import annotations

import asyncio
import contextlib
import threading
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Literal, Self
from urllib.parse import urlsplit

import structlog

from nexus_api.core.config import Settings
from nexus_api.llm.pricing import TokenUsage

if TYPE_CHECKING:
    from types import TracebackType

    from opentelemetry.sdk.trace.export import SpanExporter

logger = structlog.stdlib.get_logger(__name__)

ObservationKind = Literal["span", "chain", "agent", "retriever", "tool", "generation"]

# Metadata values longer than this are dropped: long strings are content, not metadata.
MAX_METADATA_STR = 100
MAX_METADATA_LIST = 50
_SHUTDOWN_TIMEOUT_S = 3.0
_ERROR_STATUSES = frozenset({"error", "failed", "crashed", "timeout"})
# Normal endings: default level. Anything else (cancelled, truncated, refused...) warns.
_OK_STATUSES = frozenset({"ok", "complete", "no_context"})


def _scalar(value: Any) -> bool:
    if value is None or isinstance(value, bool | int | float):
        return True
    return isinstance(value, str) and len(value) <= MAX_METADATA_STR


def clean_metadata(metadata: dict[str, Any]) -> dict[str, Any]:
    """Keep short scalars and short lists of them; drop everything else (content)."""
    out: dict[str, Any] = {}
    for key, value in metadata.items():
        if isinstance(value, Decimal):
            value = float(value)
        elif isinstance(value, tuple | set | frozenset):
            value = list(value)
        if _scalar(value) or (
            isinstance(value, list)
            and len(value) <= MAX_METADATA_LIST
            and all(_scalar(v) for v in value)
        ):
            out[str(key)[:64]] = value
    return out


def _metadata_only_mask(*, data: Any, **_: Any) -> Any:
    """Backstop when content is off: pass clean metadata, drop anything else."""
    if isinstance(data, dict) and clean_metadata(data) == data:
        return data
    return None


def _status_of(exc: BaseException | None) -> tuple[str, str | None]:
    if exc is None:
        return "ok", None
    if isinstance(exc, asyncio.CancelledError | GeneratorExit):
        return "cancelled", None
    code = getattr(exc, "code", None)
    return "error", code if isinstance(code, str) else type(exc).__name__


class Observation:
    """One traced unit of work. This base class is the no-op (``NOOP``)."""

    __slots__ = ()

    @property
    def recording(self) -> bool:
        return False

    @property
    def trace_id(self) -> str | None:
        return None

    def child(self, name: str, *, kind: ObservationKind = "span", **metadata: Any) -> Observation:
        return self

    def generation(self, name: str, *, model: str, **metadata: Any) -> Observation:
        return self

    def update(self, **metadata: Any) -> None:
        """Attach metadata (cleaned: short scalars only)."""

    def content(self, *, input: Any = None, output: Any = None) -> None:
        """Attach text content; ignored unless ``TRACE_CONTENT=true``."""

    def usage(self, usage: TokenUsage | None, cost_usd: Decimal | float | None) -> None:
        """Tokens and cost of a generation."""

    def end(self, status: str = "ok", *, error: str | None = None) -> None:
        """End once; later calls are ignored."""

    def end_for(self, exc: BaseException | None) -> None:
        """End with the status an exception implies (``None``: ok)."""
        status, error = _status_of(exc)
        self.end(status, error=error)

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.end_for(exc)


NOOP = Observation()


class _LangfuseObservation(Observation):
    __slots__ = ("_ended", "_raw", "_tracing")

    def __init__(self, tracing: Tracing, raw: Any) -> None:
        self._tracing = tracing
        self._raw = raw
        self._ended = False

    @property
    def recording(self) -> bool:
        return True

    @property
    def trace_id(self) -> str | None:
        value = getattr(self._raw, "trace_id", None)
        return value if isinstance(value, str) else None

    def _start(self, name: str, kind: str, metadata: dict[str, Any], **extra: Any) -> Observation:
        try:
            raw = self._raw.start_observation(
                name=name, as_type=kind, metadata=clean_metadata(metadata), **extra
            )
        except Exception as exc:
            self._tracing.failed("start", exc)
            return NOOP
        return _LangfuseObservation(self._tracing, raw)

    def child(self, name: str, *, kind: ObservationKind = "span", **metadata: Any) -> Observation:
        return self._start(name, kind, metadata)

    def generation(self, name: str, *, model: str, **metadata: Any) -> Observation:
        return self._start(name, "generation", metadata, model=model)

    def update(self, **metadata: Any) -> None:
        if self._ended:
            return
        try:
            self._raw.update(metadata=clean_metadata(metadata))
        except Exception as exc:
            self._tracing.failed("update", exc)

    def content(self, *, input: Any = None, output: Any = None) -> None:
        if self._ended or not self._tracing.content_enabled:
            return
        try:
            self._raw.update(input=input, output=output)
        except Exception as exc:
            self._tracing.failed("content", exc)

    def usage(self, usage: TokenUsage | None, cost_usd: Decimal | float | None) -> None:
        if self._ended or usage is None:
            return
        try:
            self._raw.update(
                usage_details={
                    "input": usage.input_uncached,
                    "cache_creation_input_tokens": usage.cache_creation,
                    "cache_read_input_tokens": usage.cache_read,
                    "output": usage.output,
                },
                cost_details={"total": float(cost_usd)} if cost_usd is not None else None,
            )
        except Exception as exc:
            self._tracing.failed("usage", exc)

    def end(self, status: str = "ok", *, error: str | None = None) -> None:
        if self._ended:
            return
        self._ended = True
        try:
            normal = status in _OK_STATUSES and error is None
            self._raw.update(
                metadata=clean_metadata({"status": status, "error": error}),
                level=None if normal else ("ERROR" if status in _ERROR_STATUSES else "WARNING"),
                status_message=None if normal else (error or status)[:MAX_METADATA_STR],
            )
            self._raw.end()
        except Exception as exc:
            self._tracing.failed("end", exc)


class Tracing:
    """The process's tracer. ``Tracing(None)`` (or unconfigured settings) is a no-op."""

    def __init__(
        self, settings: Settings | None, *, span_exporter: SpanExporter | None = None
    ) -> None:
        self._settings = settings
        self._client: Any = None
        self._reported = False
        self.problem: str | None = None
        if settings is None or not settings.tracing_configured:
            return
        assert settings.langfuse_secret_key is not None  # noqa: S101 - tracing_configured
        try:
            # Imported lazily: an untraced process never loads the SDK.
            from langfuse import Langfuse
            from opentelemetry.sdk.trace import TracerProvider

            self._client = Langfuse(
                public_key=settings.langfuse_public_key,
                secret_key=settings.langfuse_secret_key.get_secret_value(),
                base_url=settings.langfuse_base_url,
                # Never the global provider; no atexit flush (it could block exit ~6 s).
                tracer_provider=TracerProvider(shutdown_on_exit=False),
                sample_rate=settings.tracing_sample_rate,
                mask=None if settings.trace_content else _metadata_only_mask,
                environment=settings.app_env,
                span_exporter=span_exporter,
            )
        except Exception as exc:
            self.problem = type(exc).__name__
            logger.warning("tracing_setup_failed", error_type=self.problem)
            self._client = None

    @property
    def enabled(self) -> bool:
        return self._client is not None

    @property
    def content_enabled(self) -> bool:
        return self._settings is not None and self._settings.trace_content

    def failed(self, operation: str, exc: Exception) -> None:
        """Log the first tracing error at warning level, later ones at debug."""
        log = logger.debug if self._reported else logger.warning
        self._reported = True
        log("tracing_error", operation=operation, error_type=type(exc).__name__)

    def start(self, name: str, *, kind: ObservationKind = "span", **metadata: Any) -> Observation:
        """A root observation (a new trace), tagged with the current request id."""
        if self._client is None:
            return NOOP
        bound = structlog.contextvars.get_contextvars()
        request_id = bound.get("request_id")
        # The opaque user id (M5; never an email): traces can be filtered per account.
        user_id = bound.get("user_id")
        try:
            raw = self._client.start_observation(
                name=name,
                as_type=kind,
                metadata=clean_metadata({"request_id": request_id, "user_id": user_id, **metadata}),
            )
        except Exception as exc:
            self.failed("start", exc)
            return NOOP
        return _LangfuseObservation(self, raw)

    def status(self) -> dict[str, Any]:
        settings = self._settings
        target = None
        if settings is not None and settings.tracing_enabled:
            parts = urlsplit(settings.langfuse_base_url)
            target = f"{parts.scheme}://{parts.hostname}" + (f":{parts.port}" if parts.port else "")
        return {
            "enabled": self.enabled,
            "requested": bool(settings and settings.tracing_enabled),
            "content": self.enabled and self.content_enabled,
            "sample_rate": settings.tracing_sample_rate if settings else None,
            "target": target,
            "problem": self.problem
            or (
                "TRACING_ENABLED is set but LANGFUSE_PUBLIC_KEY/LANGFUSE_SECRET_KEY are missing"
                if settings and settings.tracing_enabled and not settings.tracing_configured
                else None
            ),
        }

    def flush(self) -> None:
        """Export what is buffered now (blocking). Tests only: never on a request path."""
        if self._client is not None:
            self._client.flush()

    async def shutdown(self, wait_s: float = _SHUTDOWN_TIMEOUT_S) -> None:
        """Flush and stop, waiting at most ``wait_s`` seconds."""
        client, self._client = self._client, None
        if client is None:
            return
        loop = asyncio.get_running_loop()
        done: asyncio.Future[None] = loop.create_future()

        def finish(error: BaseException | None) -> None:
            if not done.done():
                if error is None:
                    done.set_result(None)
                else:
                    done.set_exception(error)

        def run() -> None:
            error: BaseException | None = None
            try:
                client.shutdown()
            except Exception as exc:
                error = exc
            # RuntimeError: the loop is gone, so nobody is waiting any more.
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(finish, error)

        # A daemon thread, not the default executor: the event loop's teardown waits for
        # executor threads, which would undo the bound when the collector is unreachable.
        threading.Thread(target=run, name="tracing-shutdown", daemon=True).start()
        try:
            await asyncio.wait_for(asyncio.shield(done), wait_s)
        except TimeoutError:
            logger.warning("tracing_shutdown_timeout", wait_s=wait_s)
        except Exception as exc:
            logger.warning("tracing_shutdown_failed", error_type=type(exc).__name__)


DISABLED = Tracing(None)
