# ADR 0022: Agent orchestration with an explicit LangGraph `StateGraph`

* Status: Accepted (M3, 2026-11-28)

## Context
Some questions need several lookups: comparing documents, combining facts, reading specific
pages. The approved M3 scope is an explicit **Agent** mode next to the unchanged **RAG** mode,
orchestrated with LangGraph on Sonnet 5.5 at effort `medium`.

## Decision
* **Graph:** `START → agent → (tool calls?) → tools → agent … → END`, built explicitly in
  `agent/graph.py`. No prebuilt agent, no checkpointer.
* **State:**
  * `AgentState`: messages, `model_calls`, `tool_calls`, `final`, `done` and `stop_reason`;
    routing reads only this.
  * Run-local bookkeeping (evidence list, citation resolver, cost, repeat cache) lives on
    the `AgentRunner`.
* **Model boundary:**
  * `AgentModel` protocol, implemented by `ClaudeAgentModel` (`ChatAnthropic.bind_tools`)
    and scripted fakes in tests.
  * The conversation stays LangChain messages, because Claude's assistant turns (including
    thinking blocks and their signatures) must be sent back unchanged in a tool loop.
* **Tool choice:**
  * `auto`, or `none` for the forced final answer.
  * Sonnet 5.5 rejects forced tool use (`any`/`tool`).
  * `tool_choice` is passed as a **dict**: LangChain reads the *string* `"none"` as a forced
    call to a tool named "none" and, with thinking enabled, silently drops it. The offline
    contract test caught this.
* **Execution:**
  * The graph runs in **its own asyncio task**, with events passed through a queue.
  * sse-starlette cancels through an anyio cancel scope that re-delivers cancellation at
    every `await`, which cut LangGraph's own cleanup short. The model stream inside the
    node leaked and was later finalised by garbage collection.
  * Cancelling a separate task lets LangGraph cancel the node normally, which closes the
    HTTP response to Anthropic. Reproduced in an isolated experiment; fixed and tested
    (`test_client_disconnect_cancels_the_run`).
* **Events** go through LangGraph's custom stream writer: `step`, `tool_call`,
  `tool_result`, then `delta` and `citation` (with `step`), then `done` or `error`.
* **Citations:**
  * Tool results carry `search_result` blocks.
  * The spike verified live that `search_result_index` counts every search result in the
    request in order of appearance. The runner keeps that list (`evidence`) and resolves
    citations against it.
  * The `source` echoed by the API must also match, or the citation is dropped.

## Alternatives
* Prebuilt `create_react_agent`: hides the loop we must bound and audit.
* Claude Managed Agents: Anthropic would host the loop. Rejected because the tools need the
  local PostgreSQL, and the roadmap specifies LangGraph.
* LangGraph checkpointer (`langgraph-checkpoint-postgres`): needs `psycopg` 3 next to
  `asyncpg` and pays off only for resumable or human-in-the-loop runs, which M3 does not
  need (ADR 0024).

## Consequences
* \+ Limits are enforced in code at node boundaries (ADR 0023). The trace is explicit;
  cancellation and timeouts close the upstream request.
* − LangChain message types appear in the agent package (not in RAG mode).
* − Sending LangChain's `anthropic-version: 2023-06-01` header is accepted for now; the
  live tests exercise every feature used.
