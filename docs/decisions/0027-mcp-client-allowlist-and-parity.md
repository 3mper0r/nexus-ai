# ADR 0027: The agent's optional MCP backend: allowlist, pinned schemas, parity

* Status: Accepted (M4, 2026-11-29)

## Context
Approved decision 7: agent tools run **directly** by default; MCP is an optional path
(`AGENT_TOOL_BACKEND=direct|mcp`). An MCP server is a separate program whose tool list and
schemas can change ("rug pull"), and whose output is untrusted. `langchain-mcp-adapters`
requires `mcp<2.0` and conflicts with FastMCP 4 (spike S9).

## Decision
* `McpToolExecutor` implements the same `ToolExecutor` protocol as the direct executor,
  using **FastMCP's native client**. The graph, limits, repeat cache, trace and citation
  validation are unchanged.
* **Discovery with an allowlist:** at connect time the tool list is read; only the three
  allowlisted names are used, and only if each input schema's SHA-256 equals the pinned
  value (`PINNED_SCHEMA_HASHES`; a unit test compares them with the published schemas).
  A missing or changed tool is refused, the backend reports itself unavailable on
  `/llm/status`, and calls return `tool_unavailable` errors. Extra tools are ignored.
* **Untrusted results:** structured content is validated with Pydantic; ids must be
  UUIDs; passages are trimmed to the run's retrieved-text grant; `search_result` blocks are
  rebuilt locally, so citations and page validation work exactly as in direct mode.
* **stdio child:** our own server (`sys.executable -m nexus_api.mcp`), started in the
  background at app startup, with:
  * an **environment allowlist** (database, embedding, limits, logging, `PATH`, `HOME`,
    …; never `ANTHROPIC_API_KEY` or Langfuse keys);
  * the database, embedding and limit values taken from the **parent's `Settings`**, not
    the raw environment (audit: otherwise a parent built with explicit settings would
    have searched another database);
  * `keep_alive=False`: FastMCP's default keeps the child alive after the client closes
    (spike S2).
* **Timeouts and cancellation:** each call has `MCP_CALL_TIMEOUT_SECONDS`; cancelling the
  agent cancels the in-flight request (MCP cancellation notification). The agent's own
  per-tool timeout and run limits still apply on top.

## Verification
* In-memory parity (real PostgreSQL): the same scripted run through direct and MCP
  execution gives identical tool results, citations, answer, step statuses, and under low
  limits the same refusals and text trimming.
* **Real stdio** (`tests/integration/test_mcp_stdio.py`): the app with
  `AGENT_TOOL_BACKEND=mcp` spawns the child; all three tools run in an agent turn;
  citations keep their pages; canary keys in the parent's environment never appear in
  `/proc/<child>/environ`; cancelled calls leave the session usable; no child survives
  shutdown.
* The README's client command was checked with the official `mcp` SDK client
  (`docs/milestones/m4-spike/mcp-sdk-client-check.json`).

## Consequences
* \+ A server change cannot silently widen what the agent can call.
* − Changing a tool schema deliberately needs a hash update (the test says which).
* − MCP adds a process and a round trip (~ms locally) and needs its own model copy; that
  is why `direct` stays the default.
