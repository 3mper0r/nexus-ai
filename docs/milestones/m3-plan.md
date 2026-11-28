# M3 Implementation Plan: A controlled LangGraph agent with tools

* Date: 2026-11-28
* Status: **Approved 2026-11-28** (decisions below). Implemented; see
  [m3-report.md](m3-report.md).
* Builds on: M2 (grounded answers, budget ledger, SSE, cancellation). Roadmap row 4
  (`m1-plan.md` §0): "LangGraph agent, MCP/FastMCP tool server".
* Facts checked on 2026-11-28:
  * PyPI: `langgraph` 1.2.24 (requires `langchain-core>=1.4.7,<2`; we have 1.8.5) and
    `langgraph-checkpoint-postgres` 3.2.1 (needs `psycopg` 3, not our `asyncpg`).
  * Claude API reference:
    * Sonnet 5.5 **rejects forced `tool_choice`** (`any`/`tool` → 400).
    * `strict: true` guarantees schema-valid tool arguments.
    * JSON outputs (`output_config.format`) are **incompatible with citations** (400).
    * `search_result` blocks are allowed inside `tool_result` content, with citations.
    * API version 2026-10-21 rejects `citations` on `text` in `user` messages.

## Approved decisions (supersede §1 where they differ)

| Topic | Decision |
|---|---|
| Mode | Explicit **Agent** mode toggle next to the existing **RAG** mode |
| Orchestration | LangGraph |
| Model | Sonnet 5.5 at **medium** effort |
| Tools | Three read-only tools: semantic search, list documents, read pages |
| Limits | 6 model calls, 10 tool calls, 120 s and **$0.15 estimated cost** per run; 2 concurrent agent runs |
| Accounting | Reuse the daily budget and the usage ledger |
| State | Persisted in our PostgreSQL architecture (no checkpointer) |
| MCP | **Moved to M4** (D10 phase C dropped from M3) |
| Structured outputs | A focused extraction endpoint with Pydantic-validated output, no extra abstractions |
| Spike budget | Live spend ≤ $0.10 |

## Capability spike results (2026-11-28)

**Offline**, capturing the request bodies LangChain builds through an `httpx2` mock transport:
* `strict: true` and `tool_choice` reach the API, and effort lands in `output_config`.
* A `ToolMessage` whose content is a list of `search_result` blocks passes through
  unchanged.
* Thinking blocks round-trip with their signatures.
* Usage is reported per call.
* LangChain pins `anthropic-version: 2023-06-01`.

**Live**, $0.0101 against the $0.10 cap, report saved on the first run:

| # | Check | Result |
|---|---|---|
| 1 | Strict tools + `tool_choice: auto`, effort `medium` | ✓ accepted; Claude made 2 tool calls in parallel in one turn |
| 2 | `search_result` in `tool_result`; thinking passed back | ✓ second call accepted, `end_turn` |
| 3 | Citation index space | ✓ `search_result_index` counts across all tool results in order (0 = first tool result, 1 = second); each citation also carries `source` and `title` |
| 4 | Usage per call | ✓ (no cache without a breakpoint, which is now added on the system prompt) |
| 5 | `with_structured_output(method="json_schema")` | ✓ valid `facts`/`pages` |

**Found later, by the offline contract tests:**
* `bind_tools(tool_choice="none")` is read as a forced call to a tool named "none" and
  silently dropped when thinking is on. It is now passed as `{"type": "none"}`.
* LangChain's default structured-output method forces a tool call, which Sonnet 5.5
  rejects. `method="json_schema"` is required.

## 0. Goal

Questions that one retrieval pass cannot answer well should get an answer. Examples:
* "Compare the leave rules in the handbook with the travel policy."
* "What does chapter 3 of GeoTopo say about X, and is it consistent with page 80?"
* "Which documents mention passwords?"

A **bounded agent** decides which read-only tools to call (search, list documents, read
pages), then answers with the **same validated, page-accurate citations as M2**. The agent
runs on LangGraph with explicit state, hard limits on steps, tool calls, time, tokens and
money, and a persisted, inspectable trace.

The M2 single-pass answer stays the **default**. The agent is an explicit mode, because it
is slower and several times more expensive.

## 1. Proposed decisions (for approval)

| # | Topic | Recommendation | Alternatives and why not |
|---|---|---|---|
| **D1** | Orchestration | **LangGraph 1.2.x `StateGraph`, built explicitly**: nodes `agent` (model call) → `tools` (our executor) → `agent` …, with a `guard` node that enforces the limits before every model call. No prebuilt `create_react_agent` | Prebuilt agent: hides the loop we must control and audit. Hand-written loop: fine technically, but the roadmap asks for LangGraph and its explicit state, edges and streaming are worth learning. **Claude Managed Agents** was considered (Anthropic hosts the loop): rejected, because our tools need the local PostgreSQL and the roadmap specifies LangGraph |
| **D2** | Model and API surface | `ChatAnthropic.bind_tools(tools, strict=True, tool_choice="auto")`, model `claude-sonnet-5-5`, adaptive thinking, effort **`medium`** for the agent (`low` stays for M2). **Thinking blocks are passed back unchanged** between tool calls | Forced `tool_choice` is impossible on Sonnet 5.5; the prompt states when tools must be used, and code checks it |
| **D3** | Tools (all **read-only**) | `search_documents(query, document_ids?, top_k≤8)` returns `search_result` blocks, so **native citations work through tools**. `list_documents(filter?)` returns metadata only. `read_pages(document_id, page_start, page_end ≤ +2)` returns `search_result` blocks per chunk. No write, delete, network, shell or code tools | A "delete document" or "web search" tool: an action surface without authentication (M5) is a risk with no product need |
| **D4** | Structured outputs | (a) **strict tool schemas** for every tool, plus Pydantic validation in the executor: defence in depth, and the SDK strips unsupported constraints (`maxLength`, `minimum`), so we re-check them. (b) **One structured endpoint**: `POST /documents/{id}/extract` returns a fixed schema (`key_facts: [{fact, page}]`) via `output_config.format`, with every `page` validated against the document's chunks. It is kept separate from the agent, because JSON output and citations cannot be combined | A structured final agent answer: loses native citations (400 when combined) |
| **D5** | State and persistence | Our own tables: `agent_runs` (status, limits, totals) and `agent_steps` (one row per model call or tool call: name, validated input, result summary, tokens, cost, timing). Written in short transactions **between** steps, never during a model call. **No LangGraph checkpointer** in M3 | `langgraph-checkpoint-postgres`: adds the `psycopg` driver and a second schema. It only pays off for resumable or human-in-the-loop runs, which M3 does not need (read-only tools, runs ≤ 2 min) |
| **D6** | Controlled execution loop | Hard limits, each configurable and enforced by `guard`: **max 6 model calls**, **max 10 tool calls**, **max 3 tool calls in parallel**, **120 s wall clock**, **per-run budget $0.15**, **≤ 40k characters of tool results** per run, identical repeated calls answered from a run-local cache, LangGraph `recursion_limit` as a backstop. On a limit, one **final call without tools** ("answer from what you have, say what is missing"); if that fails, a stored `limit_reached` outcome | Soft prompt-only limits: not enforceable |
| **D7** | Cost limits | Reuse the M2 ledger: **every model call reserves its worst case** under the advisory lock (daily budget) **and** against the run cap; actual cost replaces the reservation. `llm_usage` gains `run_id` and `kind` (`answer`/`agent`/`extract`). Concurrency: agent runs share the 4 slots and are capped at **2 concurrent agent runs** | Reserving per run up front: the run's worst case (6 × $0.03+) would block the $1 budget too early |
| **D8** | Streaming and UI | Same SSE proxy. New events: `step` (model call n), `tool_call` (name and validated arguments), `tool_result` (summary: hit count and pages, never raw text), then `delta`, `citation`, `done` as in M2. `/chat` gets an **"Agent" toggle** per question, and the answer shows a collapsible trace. Stop cancels the run between or inside steps | A separate `/agent` page: duplicates the chat UI |
| **D9** | Security (no authentication until M5) | See §4. Tool results are untrusted data. Tools are allowlisted by name; unknown names, invalid arguments or out-of-range pages return a `tool_result` error, never an exception. Read-only DB role usage is enforced in code (tool repository functions only `SELECT`) | — |
| **D10** | MCP (roadmap) | **Phase C, optional and last:** a **FastMCP** server exposing the *same three read-only tools*, **stdio transport only** (no network listener, so no auth needed yet), reusing the executor and its validation. If time is short, move it to M4 | An HTTP MCP server before authentication: exposes documents to the network |
| **D11** | Testing | (1) Capability spike (§3). (2) A **scripted fake chat model** that emits `tool_calls`, to test the graph: limits, errors, cancellation, parallel calls, repeated calls. (3) Wire-format contract tests (`tool_use`/`tool_result`, `search_result` in tool results, thinking blocks passed back) over `httpx2.MockTransport`. (4) **Live opt-in** `-m llm` agent tests under a **$0.50 cap**, with ledger and report as in M2. (5) Mutation checks on the guard and budget | — |

## 2. Scope

**In:**
* the agent graph and its three tools;
* agent mode in `/chat` with the trace;
* `/documents/{id}/extract`, the structured-output endpoint;
* limits, budget and ledger extensions;
* `agent_runs` and `agent_steps` with a migration;
* SSE events and UI;
* cancellation and recovery (`interrupted` runs);
* tests, ADRs, report and learning materials;
* the optional FastMCP stdio server (D10).

**Out:**
* write, delete or external tools, web search and code execution;
* authentication and multi-user (M5);
* Langfuse and RAGAS (M4);
* query rewriting in M2 mode;
* durable job queue and resumable runs;
* multi-agent setups;
* memory across conversations.

## 3. Step 1: capability spike (offline first, then ≤ $0.10 live)

Each item must hold, or the design changes as noted:

1. `bind_tools(..., strict=True)` sends `strict` and Sonnet 5.5 accepts it with
   `tool_choice: auto`.
2. A `ToolMessage` whose content is a list of `search_result` blocks passes through
   LangChain unchanged. **Fallback:** the official SDK for the agent node only, behind the
   same interface as in M2.
3. Citations in the final answer reference **tool-result** search results correctly: index
   space, block ranges. This drives how `CitationResolver` maps them across several tool
   results.
4. Thinking blocks (with signatures) survive the AIMessage → next request round trip in a
   tool loop. Preserved-thinking rules mean they must not be edited.
5. LangGraph `astream(stream_mode=["messages", "updates"])` delivers token deltas and step
   boundaries, and task cancellation closes the upstream HTTP response.
6. Usage per model call is available for the ledger, including cache reads: the tool
   definitions and system prompt form a cacheable prefix.
7. LangChain's pinned `anthropic-version: 2023-06-01` supports everything above. If not,
   override the header deliberately and document the API-version differences.

## 4. Security design

* **Indirect prompt injection:**
  * The main residual risk. Tool results and documents are data.
  * The system prompt says so, and no tool can act on the world, so the worst case is a
    misleading answer, visible through citations and the trace.
  * The live tests include a document instructing the agent to call tools in a loop or to
    reveal the system prompt.
* **Arguments are untrusted model output:**
  * Pydantic validation and allowlists: UUIDs must exist, page ranges are clamped and
    bounded, `top_k ≤ 8`, string lengths are limited.
  * Errors go back to the model as a `tool_result` with `is_error`, which also counts
    toward the limits.
* **Resource exhaustion:** the D6 limits, per-tool timeouts (5 s), result size caps, a run
  cap and the daily budget, and at most 2 concurrent agent runs.
* **Data exposure:**
  * Tool outputs contain document text only, never settings, paths, IDs of other tables
    or secrets.
  * The trace stores argument values and result summaries, not full passages (those are
    already in chunks).
* **No new network listener** (MCP over stdio). The API key stays server-side, and there
  are no new browser-visible endpoints apart from the proxy route's new events.
* **Transactions:** none open during model calls or tool fan-out. Each tool call opens its
  own short read session.

## 5. Cost model (estimate, to be measured in the spike)

* An agent run is typically **2–4 model calls**. Per call: system + tools ≈ 2.5k tokens
  (cached after the first call); growing tool results ≈ 1–6k; output 100–400 tokens,
  including thinking at effort `medium`.
* Estimate: **$0.02–0.06 per run**, against M2's measured $0.003–0.008 per answer.
* Worst case allowed: the $0.15 run cap.
* The daily $1 budget admits at least 6 worst-case runs, and typically 20–40.

## 6. Phases

* **A. Core (spike → graph → tools → limits → persistence → SSE):**
  * spike report;
  * migration `0005` (`agent_runs`, `agent_steps`, ledger columns);
  * `agent/` package (`state.py`, `graph.py`, `tools.py`, `guard.py`, `service.py`);
  * API mode flag;
  * tests at every layer.
* **B. UI and structured outputs:**
  * agent toggle and trace in `/chat`;
  * `/documents/{id}/extract` with page validation, and a minimal UI on the document page;
  * live tests and measurements.
* **C. MCP (optional, D10):** FastMCP stdio server with the same tools, a contract test via
  an in-process MCP client, and a README note on connecting a local MCP client.
* **D. Audit, docs and report:**
  * independent audit;
  * ADRs 0022–0027 (graph, tools and security, limits and cost, structured outputs,
    persistence, MCP);
  * README, overview, M3 report, learning guide and interview prep.

## 7. Definition of done

- [ ] The spike passes, or deviations are recorded with the chosen fallback
- [ ] Multi-hop and comparison questions are answered with validated page citations from
      tool results
- [ ] Every limit in D6 and D7 is enforced and tested (mutation-checked), and a run never
      exceeds its cap or the daily budget
- [ ] Invalid or unknown tool calls are handled as tool errors; injection live test passes
- [ ] Trace persisted and shown; Stop cancels mid-run; crash leaves `interrupted`
- [ ] Structured extraction returns schema-valid JSON with validated pages
- [ ] No transaction during model calls; key never in browser, logs or traces
- [ ] Routine CI unchanged in its independence: no key, no model, no network
- [ ] Live cost and latency measured within a ≤ $0.50 testing budget
- [ ] M0–M2 behaviour unchanged (all earlier tests pass)
- [ ] Docs and learning materials; audit; commit only on approval

## 8. Open questions for approval

1. Agent mode as an explicit toggle (recommended), or automatic routing? Routing would
   need an extra classification call, which costs money and is less predictable.
2. Effort `medium` for the agent: approve, or keep `low` and measure quality first?
3. Limits in D6 and D7 ($0.15 per run, 6 model calls, 10 tool calls, 2 concurrent runs):
   approve the defaults?
4. MCP (D10): in M3 as phase C over stdio, or move it to M4?
5. Is the structured-extraction endpoint (D4b) wanted, or should structured outputs stay
   limited to strict tool schemas in M3?
