# M4 Implementation Plan: MCP, observability (Langfuse) and evaluation (RAGAS)

* Date: 2026-11-28
* Status: **Approved 2026-11-28; implemented, audited and accepted 2026-11-29**
  ([m4-report.md](m4-report.md)).
* Builds on: M3 (agent mode, tools, ledger). MCP was moved here from M3. Roadmap row 5:
  "Langfuse tracing, RAGAS evaluation".
* Facts checked on PyPI on 2026-11-28:

  | Package | Version | License | Note |
  |---|---|---|---|
  | `fastmcp` | 4.2.6 | Apache-2.0 | requires `mcp>=2.3,<3` |
  | `mcp` | 2.3.0 | MIT | |
  | `langchain-mcp-adapters` | 0.3.2 | MIT | requires **`mcp<2.0`**: **incompatible with fastmcp 4** |
  | `langfuse` | 5.2.0 | MIT | OpenTelemetry-based SDK |
  | `ragas` | 0.4.4 | Apache-2.0 | hard-depends on `openai`, `langchain-openai`, `langchain-community`, `datasets` |

## Approved decisions (supersede §1 and close §7)

| # | Decision |
|---|---|
| 1 | **MCP transport: stdio only.** HTTP (including on `127.0.0.1`) is deferred until authentication and deployment requirements justify it. No network listener in M4 |
| 2 | **FastMCP 4 with its native MCP client** behind our `ToolExecutor`. No `langchain-mcp-adapters` (it requires `mcp<2.0` and conflicts with fastmcp 4's `mcp>=2.3`) |
| 3 | **Langfuse self-hosted locally** through an optional Docker Compose profile. **Disabled by default, metadata-only by default.** Tracing failures (unreachable server, exporter errors, misconfiguration) **must never interrupt** the application: export is asynchronous and best-effort, errors are logged and swallowed, and this is tested with a failing exporter |
| 4 | **Evaluation judge: Claude Sonnet 5.5** through our existing Anthropic integration (`ChatAnthropic`, the shared price table and ledger). **Same-model bias is a known limitation:** the judge is the same model that generated the answers, so it may favour its own phrasing and reasoning, and miss the same mistakes. Mitigations: deterministic metrics carry the primary signal (retrieval metrics, citation validity, page accuracy, unanswerable and injection checks); judge prompts are fixed and versioned; scores are compared across our own variants rather than read as absolute; a small human-labelled subset checks agreement. A cross-model judge remains an option |
| 5 | **RAGAS evaluation budget: at most $0.50 per run** (`EVAL_BUDGET_USD`, hard cap, judge cache, ledger kind `eval`) |
| 6 | **Initial capability spike: at most $0.10** of live spend, with saved reports |
| 7 | **Agent tool execution: `direct` by default**; MCP is an optional, configurable path (`AGENT_TOOL_BACKEND=direct\|mcp`) |
| 8 | **No duplicated business logic:** the MCP server and client reuse the document services, Pydantic validation, read-only permissions and execution limits from `agent/tools.py` and `documents/` |
| 9 | **Evaluation dependencies are isolated** (`uv` dependency group `eval`): never installed in the API runtime or routine CI |
| 10 | **Offline CI and all M0–M3 functionality are preserved**; every existing test must keep passing |

**Deployment consideration (M6):** generation, agent and extraction concurrency limits
(`LLM_MAX_CONCURRENT_GENERATIONS`, `AGENT_MAX_CONCURRENT_RUNS`) are **per process**. With
several API workers or replicas, each applies its own limits, so the effective totals
multiply. The daily budget is already global, because reservations go through a
PostgreSQL advisory lock. Before multi-process deployment, move the slots to a shared
mechanism, for example database-backed counters under the same lock, or a fixed
single-worker deployment for the API.

## Capability spike results (2026-11-28)

**Live spend: $0.0664** (cap $0.10). Raw reports are in [m4-spike/](m4-spike/). **Verdict:
proceed**; every finding has a design answer.

| # | Check | Result | Consequence for the implementation |
|---|---|---|---|
| S1 | FastMCP 4.2.6 server + native client (in-memory) | ✓ discovery (strict input schemas, `additionalProperties: false`, `readOnlyHint`), structured JSON results, strict argument validation, internal error details masked, resources and templates, cancellation reaches the server handler, client usable afterwards | Server validates with our Pydantic models; results are structured JSON |
| S2 | stdio subprocess lifecycle | **Leak:** `StdioTransport` defaults to `keep_alive=True`, so the server process **survives** the client context. With `keep_alive=False` it is gone at once; cancellation over stdio reaches the handler | The client always sets `keep_alive=False` (tested) |
| S3 | Citations through MCP | MCP has no `search_result` content type | The server returns structured passages (document, source, chunk, page, text); the client rebuilds `search_result` blocks, so the evidence and citation path is unchanged |
| S4 | Langfuse v5, disabled and failing | Creating a span costs < 1 ms; an unreachable collector costs nothing per request but `flush()` **blocks ~6 s**; a raising exporter is swallowed; **client resources are shared per public key (first configuration wins)**; any `output` passed is exported verbatim | Never flush on the request path; bounded flush at shutdown; tests use unique keys; a `mask` hook drops all input and output as a second line of defence |
| S5 | Langfuse self-hosted (v4.88) | 6 services (web, worker, ClickHouse, MinIO, Redis, Postgres), **≈ 2.9 GiB RAM** idle, ≈ 3 GB images; only `127.0.0.1:3100` published. End-to-end: a span and a generation with usage and cost stored; **masked output stored as null** (the saved `spike-langfuse-e2e.json` is an early 404 attempt; re-verified with the implementation in `tracing-e2e.json`). v4 runs "events only": reads go through `/api/public/v2/observations` | The Compose profile is reasonable on this machine (30 GiB). Documented as optional |
| S6 | RAGAS 0.4.4 judge request shape (offline) | `llm_factory(provider="anthropic")` uses instructor **JSON mode**: no tools, no forced `tool_choice`, no `temperature`, `max_tokens` 1024, so it is compatible with Sonnet 5.5. **instructor retries up to 4×** on validation errors | Count every judge request against the cap (HTTP hooks), not every metric |
| S7 | RAGAS live: Sonnet 5.5 judge + local e5 embeddings | 3 samples × 4 metrics: faithfulness 1.0 / 1.0 / **0.5** (the planted unsupported claim was caught), answer relevancy 0.87–0.97, context precision and recall 1.0. 16 judge calls, ≈ **$0.022 per sample** (4 metrics). **No OpenAI traffic** (hostnames logged) | 40 samples × 4 metrics would exceed $0.50, so the default answer evaluation is sized to fit, and judge results are cached |
| S8 | RAGAS telemetry | **RAGAS sends usage analytics by default** (`t.explodinggradients.com`, seen in the live run); `RAGAS_DO_NOT_TRACK=true` stops it (verified offline) | The runner sets it before importing ragas; a test enforces it |
| S9 | `langchain-mcp-adapters` | Requires `mcp<2.0`; fastmcp 4 requires `mcp>=2.3` | Not used (approved decision 2) |

## 0. Goal

1. **MCP:** expose NEXUS's read-only document capabilities through a standard protocol,
   so MCP clients (Claude Desktop, Claude Code, our own agent) can discover and invoke
   them, without widening what can be done.
2. **Observability:** see every request end to end: retrieval, each model call (tokens,
   cost, latency), each tool call, limits hit. Privacy-safe by default.
3. **Evaluation:** measure retrieval and answer quality on a reproducible, versioned
   dataset, so changes to prompts, models, chunking or the agent are judged by numbers,
   not anecdotes.

## 1. Proposed decisions (for approval)

| # | Topic | Recommendation | Alternatives and why not |
|---|---|---|---|
| **D1** | MCP server | **FastMCP 4** server in `nexus_api/mcp/`, exposing the **same three read-only tools** (search, list documents, read pages) and two **resources** (`nexus://documents`, `nexus://documents/{id}/pages/{n}`). It reuses `agent/tools.py`: the same Pydantic validation, limits and `DatabaseToolExecutor`. No new data paths | The low-level `mcp` SDK server: more code for the same result |
| **D2** | Transport and exposure | **stdio** (a `nexus-mcp` console script) for desktop clients; **no network listener**. HTTP transport is not implemented in M4 (approved decision 1) | HTTP by default: exposes documents to the network without authentication |
| **D3** | Discovery and invocation | A **FastMCP client** behind our existing `ToolExecutor` protocol (`McpToolExecutor`). It discovers tools (`list_tools`), **allowlists** them by name and schema hash, maps them to strict Claude tool schemas, and validates arguments locally before invoking. `AGENT_TOOL_BACKEND=direct\|mcp` (default `direct`) | `langchain-mcp-adapters`: version conflict (see above), and it would bypass our validation, limits and trace |
| **D4** | External MCP servers | **Not in M4.** Only our own server is connected; the allowlist mechanism is designed and tested for later use. A third-party server is the injection and exfiltration vector MCP is known for | Allowing configurable external servers now: security scope belongs with auth (M5) |
| **D5** | Tracing | **Langfuse SDK v5** (OpenTelemetry-based), spans created **at our own boundaries** (chat/agent/extraction service, retrieval, each model call, each tool call), carrying our request id, usage, cost, limits and outcomes. A no-op when unconfigured | The LangChain callback handler: traces LangChain internals, not our boundaries, and is harder to mask |
| **D6** | Langfuse deployment and privacy | **Optional, off by default.** Local self-hosting via a separate Compose profile (`make observability-up`). **Metadata-only by default**: counts, ids, pages, tokens, cost, latency, tool names, statuses. Question, passage and answer text only with `TRACE_CONTENT=true` (local development), and never the key | Langfuse Cloud: sends document content to a third party. Content-on by default: the privacy promise of M2 would no longer hold |
| **D7** | Evaluation dataset | A versioned, **reproducible** set in `eval/`: **self-authored EN/DE documents** generated deterministically into PDFs (like `tests/fakes.make_pdf`, no licensing issues), ~40 questions with gold answers, **gold chunks and pages**, unanswerable questions, multi-hop/agent questions, and injection probes. JSONL plus a manifest with content hashes | Public QA datasets: licensing, language and domain mismatch; no page-level gold |
| **D8** | Metrics | **Deterministic, offline:** hit@k, recall@k, MRR, nDCG@10, page accuracy (real embedding model, no API). **Answer quality, opt-in and paid:** RAGAS faithfulness, answer relevancy, context precision and context recall. **Our own checks:** citation validity, grounded rate, correct "not found" on unanswerable questions, injection resistance, and agent tool calls, cost, latency and limit hits per question | RAGAS for everything: retrieval metrics don't need an LLM judge |
| **D9** | RAGAS integration | In an **optional dependency group** (`uv sync --group eval`), never in the API image or routine CI. Judge: Claude through `ChatAnthropic` (model configurable, default `claude-sonnet-5-5` at effort `low`); embeddings: our local e5 model through a LangChain wrapper, so no OpenAI calls (verified in the spike) | `ragas` as a main dependency: pulls `openai`, `langchain-community` and `datasets` into the API |
| **D10** | Cost controls for evaluation | `make eval-answers` with a hard cap (`EVAL_BUDGET_USD`, default **$0.50**) and the same ledger (`llm_usage.kind = 'eval'`, migration). Judge results are **cached by hash** (question, answer, contexts, judge model, metric version), so re-runs are free unless inputs change. `--limit N` and `--subset` for quick runs. One-command report written to `eval/results/` (git-ignored), with a summary committed in the milestone report | Uncapped evaluation: RAGAS issues several judge calls per sample |
| **D11** | CI | **Routine CI:** MCP server/client tests over FastMCP's in-memory transport, tracing tests with an in-memory span exporter (asserting masking), eval-pipeline unit tests on fixtures. All offline. **`model.yml`:** adds the retrieval evaluation with thresholds (real model, no API). **Answer evaluation** stays local and opt-in, like `-m llm` | Paid evaluation in CI: cost and flakiness |

## 2. Scope

**In:**
* the MCP server (stdio only) with tools and resources, sharing the agent's validation;
* `McpToolExecutor` with discovery, allowlisting and invocation;
* the agent able to run on the MCP backend;
* Langfuse tracing at our boundaries, with masking and a no-op default;
* the optional Compose profile;
* the evaluation dataset and generator, the retrieval evaluation (offline) and the answer
  evaluation (RAGAS, opt-in, capped, cached);
* a ledger kind `eval` (migration `0006`);
* a `/status` panel showing tracing and eval state (configured or not);
* docs, ADRs, report and learning materials.

**Out:**
* external or third-party MCP servers;
* MCP over the network without authentication;
* authentication and multi-user (M5);
* write-capable tools;
* online and production evaluation;
* LLM-judged evaluation in CI;
* prompt management in Langfuse.

## 3. Step 1: spike (offline first; live ≤ $0.10)

1. **FastMCP 4:**
   * Run a server over the in-memory transport; check `list_tools` schemas round-trip into
     strict Claude schemas (nullable and required fields, `additionalProperties: false`).
   * Check that structured tool results can carry our `search_result` content, so
     citations survive. **Fallback:** MCP text plus our evidence mapping by `source` URI.
2. **Cancellation:** cancelling the agent cancels an in-flight MCP call (stdio and
   in-memory); no orphan subprocesses.
3. **Langfuse v5:**
   * Spans via the OTel API, attributes and usage/cost fields, masking hook.
   * No-op without keys (no network attempts).
   * Measure the self-hosting footprint (services, RAM) to decide whether the Compose
     profile is reasonable on a laptop; otherwise document Cloud as opt-in with masking
     forced on.
4. **RAGAS 0.4:** run with a `ChatAnthropic` judge and local e5 embeddings, offline apart
   from the judge. Count the judge calls per metric per sample to size the cap; confirm
   **no OpenAI calls** (network blocked except `api.anthropic.com`).
5. **Live** (≤ $0.10): 3 samples × 4 RAGAS metrics against Claude, recording cost per
   sample.

## 4. Security, privacy and cost

* **MCP:**
  * Read-only tools only, with the same Pydantic validation and size limits as the agent.
  * Results are data blocks.
  * Tool descriptions are static (no injectable text).
  * The client allowlists tool names and schema hashes, so a changed server schema is
    refused (rug-pull protection).
  * No secrets in MCP config; stdio inherits only an explicit environment allowlist.
* **Tracing:**
  * Metadata-only by default; content capture is explicit and local.
  * Sampling setting; never the key; spans are not exported anywhere unless configured.
* **Evaluation:**
  * Self-authored data only (no personal data).
  * Spend is capped, cached and recorded in the ledger.
  * The judge's prompts are fixed and versioned.
* **Budget:** evaluation uses the daily ledger and also its own run cap, so it can't
  starve the application, or vice versa (`EVAL_BUDGET_USD` checked under the same lock).

## 5. Phases

1. **Spike** (§3) → spike report.
2. **MCP:**
   * `nexus_api/mcp/server.py` (FastMCP, reusing the executor), `nexus-mcp` entry point.
   * `mcp/client.py` (`McpToolExecutor`) and `AGENT_TOOL_BACKEND`.
   * Tests: the protocol over the in-memory transport; agent on the MCP backend
     (integration, scripted model); allowlist, schema change, invalid arguments,
     cancellation.
   * README: a Claude Desktop / Claude Code config snippet.
3. **Observability:**
   * `nexus_api/observability.py`: tracer setup, masking, no-op default.
   * Spans in the chat, agent and extraction services.
   * Compose profile; tests with an in-memory exporter (span tree, attributes, masking,
     no content by default).
4. **Evaluation:**
   * `eval/` dataset generator + manifest; `nexus_api/evaluation/` (runner, retrieval
     metrics, our checks); RAGAS adapter in the `eval` group; judge cache; ledger kind
     `eval`.
   * `make eval-retrieval` (offline, real model) and `make eval-answers` (paid, capped).
   * Thresholds in `model.yml`; baseline numbers for RAG vs agent mode.
5. **Audit, docs and report:** ADRs 0026–0030 (MCP server, MCP client and allowlist,
   tracing and privacy, evaluation dataset and metrics, evaluation cost and CI); README;
   overview; M4 report; learning guide; interview prep.

## 6. Definition of done

Status as of 2026-11-29; evidence in [m4-report.md](m4-report.md) §4–§8.

- [x] Spike passes, or the fallbacks are recorded
- [x] Claude Desktop / Claude Code can list and call NEXUS tools over stdio; results cite pages (verified with the official MCP SDK client and the README command)
- [x] Agent runs on the MCP backend with identical limits, validation, citations and trace
- [x] Allowlist and schema-change refusal tested; no network listener by default
- [x] Langfuse traces show request → retrieval → model calls (tokens, cost) → tool calls; content off by default (tested)
- [x] Reproducible dataset (hash-pinned), retrieval metrics in `model.yml` with thresholds
- [x] RAGAS answer evaluation within the cap, cached, ledgered; baseline report for RAG and agent modes (judge coverage partial under the cap)
- [x] Routine CI unchanged in independence: no key, no Langfuse, no RAGAS install, no network
- [x] M1–M3 behaviour unchanged; docs, ADRs, report, learning materials; audit
- [x] Commit on approval

## 7. Open questions (resolved 2026-11-28, see Approved decisions)

1. MCP transport in M4: stdio only (recommended), or also HTTP on `127.0.0.1` behind a
   setting before authentication?
2. Langfuse: self-hosted Compose profile (recommended if the spike shows a laptop-friendly
   footprint) or Langfuse Cloud with content masking forced on?
3. Judge model for RAGAS: `claude-sonnet-5-5` at effort `low` (default), or a cheaper
   model once its price is verified and added to the price table?
4. Evaluation budget per run: $0.50 default?
5. Should the agent's default tool backend stay `direct` (recommended: fewer moving parts),
   with `mcp` as an option that proves interoperability?
