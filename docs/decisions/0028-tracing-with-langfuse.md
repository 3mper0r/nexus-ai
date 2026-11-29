# ADR 0028: Tracing with self-hosted Langfuse: off by default, metadata only, never fatal

* Status: Accepted (M4, 2026-11-29)

## Context
We need to see where time, tokens and money go per request (retrieval, each model call,
each tool call) without sending document or question text anywhere by default, and
without tracing ever breaking a request (approved decision 3). Spike S4: the Langfuse v5
SDK is OpenTelemetry-based; `flush()` against an unreachable collector blocks about 6 s;
client resources are shared per public key; anything passed as `output` is exported
verbatim.

## Decision
* **Facade** `nexus_api/observability.py`: services depend on `Tracing` and `Observation`
  only. Disabled (the default, or keys missing) means a no-op object: no SDK import, no
  threads (tested in a subprocess). `TRACING_ENABLED`, `LANGFUSE_PUBLIC_KEY`,
  `LANGFUSE_SECRET_KEY`, `LANGFUSE_BASE_URL`, `TRACING_SAMPLE_RATE`.
* **Span tree** with explicit parents (no global context):
  `chat.answer` → `retrieval`, `claude`; `agent.answer` → `claude` per model call,
  `tool.<name>` per tool call (`tool.invalid` for invalid calls, since model-chosen names
  are untrusted); `document.extract` → `claude`. Generations carry token usage (incl.
  cache read/creation) and cost from our price table.
* **Privacy:** metadata only by default: counts, ids, statuses, pages, scores, cost,
  timings, `request_id`. `clean_metadata` keeps short scalars (strings ≤ 100 chars) and
  short scalar lists, and drops everything else (nested dicts with filenames, for
  example). Errors are recorded by code or type, never by message. Text (question,
  answer, tool arguments) is sent only with `TRACE_CONTENT=true`. A `mask` hook is a
  second line of defence; since it cannot tell input from metadata, the facade enforces
  content-off itself.
* **Failure isolation:** our own `TracerProvider` (not the global one,
  `shutdown_on_exit=False`); export in the background; every SDK call guarded (first
  failure logged as a warning, later ones at debug). Never a flush on the request path.
  Shutdown is bounded (3 s) in a daemon thread, so an unreachable collector cannot hold
  the process.
* **Local Langfuse** as an optional Compose project (`make observability-up`), UI on
  `127.0.0.1:3100` only; `/status` shows whether tracing is on, the target, content mode
  and sample rate.

## Verification
In-memory exporter tests (span tree, attributes, no content, content when enabled,
failing exporter, broken SDK, bounded shutdown); end to end against the local instance
with the facade (`m4-spike/tracing-e2e.json`) and with a real API request
(`m4-spike/tracing-app-e2e.json`): input and output null, no question or page text, no
secret, usage stored, shutdown 0.15 s.

## Consequences
* \+ Cost and latency per step are visible without content leaving the machine.
* − Without content, traces explain *where* and *how much*, not *why* an answer is wrong;
  that needs `TRACE_CONTENT=true` on non-sensitive data.
* − The Langfuse stack is heavy (six services, ~2.9 GiB RAM), hence optional.
